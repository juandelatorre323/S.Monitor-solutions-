"""Call Log (Accountability): every call about a resident's whereabouts, in one log.

Three types of entry share the page and the list:
  * Official Call: staff call someone about a resident (employer, sponsor, probation...). Who it was
    about, when, the number called, who they spoke with, why, and whether the whereabouts were verified.
    Saved in call_log; the result can be corrected.
  * Resident Call-In and Monitor Check-In: Home Detention Residents calling in, and security monitors
    checking on any resident (a successful call or not), with the location verified or not. Saved in hd_calls (homedetention.py, which also
    keeps their rules and the Last Contact summary shown here).
The In House Call Log (/accountability/calls/in-house) is the same log for In House Residents only: their
official calls, and their own call-ins and check-ins while they're out.
Entries are never edited or deleted; the admin can void one with a reason and it stays on record, struck
through.

Official calls used to be a Secondary Log type. On start, any left there are moved here, each move
recorded in the audit log with the old Secondary Log number.
"""
import io
from datetime import timedelta

from flask import Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for

from . import homedetention, sites
from .db import ReadableCSV, CATEGORY_LABELS, RESIDENT_CATEGORIES, fmt, get_db, now, parse
from .security import actor_name, audit

RESULTS = {"VERIFIED": "Verified", "UNVERIFIED": "Not verified"}
FLAG = "UNVERIFIED"
PURPOSES = ["Whereabouts check", "Employment verification", "Movement plan destination", "Home / residence check",
            "Family or sponsor", "U.S. Probation Officer", "Other"]
# How a call shows wherever entries of every type are listed together (reports, Log Book, audit log).
ENTRY_TYPE = {"label": "Official Call", "results": RESULTS, "flag": FLAG}
# The entry types on the page, in the order the form offers them.
TYPES = {"official": "Official Call", "call_in": "Resident Call-In", "check_in": "Monitor Check-In"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS call_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL REFERENCES employees(id),
    location_id   INTEGER REFERENCES locations(id),      -- the resident's site when the call was logged
    ts            TEXT NOT NULL,                         -- when the call was made
    phone         TEXT NOT NULL DEFAULT '',
    contact       TEXT NOT NULL DEFAULT '',              -- who staff spoke with
    purpose       TEXT NOT NULL DEFAULT '',
    result        TEXT,                                  -- VERIFIED / UNVERIFIED / NULL (not yet)
    note          TEXT NOT NULL DEFAULT '',
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_by    TEXT,
    updated_at    TEXT,
    voided_at     TEXT,
    voided_by     TEXT,
    void_reason   TEXT,
    moved_from_secondary INTEGER UNIQUE                  -- the Secondary Log entry it came from, if any
);
CREATE INDEX IF NOT EXISTS idx_call_log_ts ON call_log(ts);
CREATE INDEX IF NOT EXISTS idx_call_log_emp ON call_log(employee_id, ts);
"""

# Secondary Log entries and calls as one list, for reports and the Log Book.
ALL_ENTRIES_SQL = """(SELECT id, employee_id, kind, ts, result, note, created_by, voided_at FROM secondary_log
    UNION ALL SELECT id, employee_id, 'official_call', ts, result,
                     TRIM(purpose || CASE WHEN contact != '' THEN ' · ' || contact ELSE '' END
                          || CASE WHEN note != '' THEN ' · ' || note ELSE '' END, ' ·'), created_by, voided_at
              FROM call_log)"""


def migrate(app):
    with app.test_request_context():
        db = get_db()
        db.executescript(SCHEMA)
        moved = db.execute("""SELECT s.*, e.location_id FROM secondary_log s JOIN employees e ON e.id = s.employee_id
                              WHERE s.kind = 'official_call' ORDER BY s.id""").fetchall()
        for s in moved:
            cur = db.execute(
                """INSERT INTO call_log (employee_id, location_id, ts, result, note, created_by, created_at,
                                         updated_by, updated_at, voided_at, voided_by, void_reason, moved_from_secondary)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (s["employee_id"], s["location_id"], s["ts"], s["result"], s["note"], s["created_by"], s["created_at"],
                 s["updated_by"], s["updated_at"], s["voided_at"], s["voided_by"], s["void_reason"], s["id"]))
            db.execute("DELETE FROM secondary_log WHERE id = ?", (s["id"],))
            db.commit()
            audit("call_moved_from_secondary", "call_log", cur.lastrowid, {"secondary_log_id": s["id"]},
                  site_id=s["location_id"], who=("system", None, "System (Call Log)"))
        db.commit()


def _residents():
    marks = ",".join("?" * len(RESIDENT_CATEGORIES))
    where, args = sites.scope("location_id")
    return get_db().execute(
        f"SELECT id, name, category FROM employees WHERE category IN ({marks}) AND active = 1{where} "
        "ORDER BY name COLLATE NOCASE", (*RESIDENT_CATEGORIES, *args)).fetchall()


def _filters():
    result = request.args.get("result") or None
    kind = request.args.get("type") or None
    category = request.args.get("category") or None
    return {"employee": request.args.get("employee", type=int), "start": request.args.get("start") or None,
            "end": request.args.get("end") or None,
            "result": result if result in RESULTS else None, "type": kind if kind in TYPES else None,
            "category": category if category in RESIDENT_CATEGORIES else None}


def query(f, limit=None):
    where, args = sites.scope("c.location_id")
    sql = ["""SELECT c.*, e.name, e.category FROM call_log c JOIN employees e ON e.id = c.employee_id
              WHERE 1=1""" + where]
    for cond, val in (("c.employee_id = ?", f.get("employee")), ("e.category = ?", f.get("category")), ("c.ts >= ?", f.get("start") and f["start"] + "T00:00:00"),
                      ("c.ts <= ?", f.get("end") and f["end"] + "T23:59:59")):
        if val:
            sql.append("AND " + cond)
            args.append(val)
    if f.get("result"):
        sql.append("AND c.result = ?")
        args.append(f["result"])
    sql.append("ORDER BY c.ts DESC, c.id DESC")
    if limit:
        sql.append(f"LIMIT {int(limit)}")
    return get_db().execute(" ".join(sql), args).fetchall()


def hd_query(f, limit=None):
    """Home Detention call-ins and check-ins, with the same filters."""
    where, args = sites.scope("c.location_id")
    sql = ["""SELECT c.*, e.name, e.category FROM hd_calls c JOIN employees e ON e.id = c.employee_id
              WHERE 1=1""" + where]
    for cond, val in (("c.employee_id = ?", f.get("employee")), ("e.category = ?", f.get("category")), ("c.ts >= ?", f.get("start") and f["start"] + "T00:00:00"),
                      ("c.ts <= ?", f.get("end") and f["end"] + "T23:59:59"),
                      ("c.location_result = ?", f.get("result")),
                      ("c.kind = ?", f.get("type") if f.get("type") in homedetention.KINDS else None)):
        if val:
            sql.append("AND " + cond)
            args.append(val)
    sql.append("ORDER BY c.ts DESC, c.id DESC")
    if limit:
        sql.append(f"LIMIT {int(limit)}")
    return get_db().execute(" ".join(sql), args).fetchall()


def entries(f, limit=None):
    """Official calls and Home Detention entries as one list, newest first. Each row is a dict with
    src "call" or "hd" and type, the key of TYPES."""
    rows = []
    if f.get("type") in (None, "official"):
        rows += [{**dict(r), "src": "call", "type": "official"} for r in query(f, limit)]
    if f.get("type") != "official":
        rows += [{**dict(r), "src": "hd", "type": r["kind"]} for r in hd_query(f, limit)]
    rows.sort(key=lambda r: (r["ts"], r["src"] == "call", r["id"]), reverse=True)
    return rows[:limit] if limit else rows


def register(app, staff_required, admin_required):

    def _row(call_id):
        row = get_db().execute("SELECT * FROM call_log WHERE id = ?", (call_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        return row

    @app.get("/accountability/calls")
    @staff_required
    def call_log():
        return _page()

    @app.get("/accountability/calls/in-house")
    @staff_required
    def in_house_calls():
        return _page(in_house=True)

    def _page(in_house=False):
        f = _filters()
        f["category"] = homedetention.IN_HOUSE if in_house else None
        if not (f["employee"] or f["start"] or f["end"] or f["result"]):
            f["end"] = now().strftime("%Y-%m-%d")
            f["start"] = (now() - timedelta(days=6)).strftime("%Y-%m-%d")
        people = [r for r in _residents() if not in_house or r["category"] == homedetention.IN_HOUSE]
        hd_people = homedetention.residents()
        new = request.args.get("new")
        return render_template(
            "accountability/calls.html", calls=entries(f, limit=2000), residents=people, in_house=in_house,
            page="in_house_calls" if in_house else "call_log",
            callers=people, can_call_in=in_house or any(r["active"] for r in hd_people),
            summary=[] if in_house else homedetention.summary(hd_people),
            hours=current_app.config["HD_CONTACT_HOURS"], types=TYPES,
            f={k: v or "" for k, v in f.items()}, results=RESULTS, flag=FLAG, purposes=PURPOSES,
            kinds=homedetention.KINDS, methods=homedetention.IN_HOUSE_METHODS if in_house else homedetention.METHODS,
            location_results=homedetention.LOCATION_RESULTS, contact_results=homedetention.CONTACT_RESULTS,
            form_type=new if new in TYPES else "official", form_employee=request.args.get("resident", type=int),
            today=now().strftime("%Y-%m-%d"), now_hm=now().strftime("%H:%M"))

    @app.post("/accountability/calls")
    @staff_required
    def add_call():
        form = request.form
        emp_id = form.get("employee_id", type=int)
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone() if emp_id else None
        try:
            ts = fmt(parse(f"{form.get('date', '')}T{form.get('time', '').strip()}:00"))
        except ValueError:
            ts = None
        result = form.get("result") or None
        purpose = form.get("purpose", "").strip()
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES or not emp["active"] \
                or not sites.in_scope(emp["location_id"]):
            flash("Pick an In House or Home Detention Resident.", "error")
        elif not ts:
            flash("Enter a date and a 24-hour time (HH:MM).", "error")
        elif result not in RESULTS:
            flash("Pick a result: Verified or Not verified.", "error")
        elif purpose not in PURPOSES:
            flash("Pick what the call was for.", "error")
        else:
            by, at = actor_name(), fmt(now())
            cur = get_db().execute(
                """INSERT INTO call_log (employee_id, location_id, ts, phone, contact, purpose, result, note,
                                         created_by, created_at, updated_by, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (emp["id"], emp["location_id"], ts, form.get("phone", "").strip()[:40], form.get("contact", "").strip()[:120],
                 purpose, result, form.get("note", "").strip()[:1000], by, at, by if result else None, at if result else None))
            get_db().commit()
            audit("call_logged", "call_log", cur.lastrowid,
                  {"employee_id": emp["id"], "ts": ts, "purpose": purpose, "result": result}, site_id=emp["location_id"])
            flash(f"Call logged for {emp['name']}.", "ok")
        return redirect(url_for("in_house_calls" if form.get("log") == "in_house" else "call_log"))

    @app.post("/accountability/calls/<int:call_id>/result")
    @staff_required
    def set_call_result(call_id):
        row = _row(call_id)
        if row["voided_at"]:
            abort(400, "That call was voided.")
        result = request.form.get("result") or None
        if result not in RESULTS:
            abort(400, "Pick a result: Verified or Not verified.")
        by, at = actor_name(), fmt(now())
        get_db().execute("UPDATE call_log SET result = ?, updated_by = ?, updated_at = ? WHERE id = ?",
                         (result, by, at, call_id))
        get_db().commit()
        audit("call_result", "call_log", call_id, {"result": result, "before": row["result"]}, site_id=row["location_id"])
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "result": result, "by": by, "at": at})
        flash("Saved.", "ok")
        return redirect(request.referrer or url_for("call_log"))

    @app.post("/accountability/calls/<int:call_id>/void")
    @admin_required
    def void_call(call_id):
        row = _row(call_id)
        reason = request.form.get("reason", "").strip()[:300]
        if row["voided_at"]:
            flash("That call is already voided.", "error")
        elif not reason:
            flash("Give a reason for voiding the call.", "error")
        else:
            get_db().execute("UPDATE call_log SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), actor_name(), reason, call_id))
            get_db().commit()
            audit("call_voided", "call_log", call_id, {"reason": reason}, site_id=row["location_id"])
            flash("Call voided. It stays in the log, struck through.", "ok")
        return redirect(request.referrer or url_for("call_log"))

    @app.get("/admin/calls.csv")
    @admin_required
    def export_calls():
        f = _filters()
        buf = io.StringIO()
        w = ReadableCSV(buf)
        w.writerow(["Record #", "Type", "Resident", "Category", "Site", "Date And Time", "Phone", "Spoke With",
                    "Purpose Or Method", "Result", "Location", "Contact", "Note", "Logged By", "Logged At",
                    "Result Set By", "Result Set At", "Voided At", "Voided By", "Void Reason",
                    "Moved From Secondary Log #"])
        names = sites.names()
        for r in reversed(entries(f)):
            call = r["src"] == "call"
            w.writerow([r["id"], TYPES[r["type"]], r["name"], CATEGORY_LABELS.get(r["category"], r["category"]),
                        names.get(r["location_id"], ""), r["ts"], r["phone"], r["contact"] if call else "",
                        r["purpose"] if call else r["method"],
                        RESULTS.get(r["result" if call else "location_result"], ""), "" if call else r["location"],
                        "" if call else homedetention.CONTACT_RESULTS.get(r["contact_result"], ""), r["note"],
                        r["created_by"], r["created_at"], (r["updated_by"] or "") if call else "",
                        (r["updated_at"] or "") if call else "", r["voided_at"] or "", r["voided_by"] or "",
                        r["void_reason"] or "", (r["moved_from_secondary"] or "") if call else ""])
        name = f"call-log-{f['start'] or 'all'}-to-{f['end'] or 'all'}.csv"
        audit("export", "call_log", "", {"file": name, "employee": f["employee"]})
        return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={name}"})
