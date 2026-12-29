"""Home Detention call-ins and security monitor check-ins, with location verification. They are entries
in the Call Log (call_log.py, /accountability/calls); the old Home Detention addresses redirect there.

Two logs on one page:
  * Call-ins: a Home Detention Resident calls in; staff record where they say they are and
    whether that location was verified (caller ID, call-back, GPS, video...).
  * Monitor check-ins: a security monitor checks on any resident, In House or Home Detention (phone call,
    visit, GPS...), and ticks whether the call was successful and whether the location was verified.

Entries can't be edited or deleted; the admin can void one with a reason and it stays visible.
A summary shows, for each active Home Detention Resident, when they were last heard from and
flags anyone not reached within HD_CONTACT_HOURS or whose last location wasn't verified.
"""
import re
from datetime import datetime, timedelta

from flask import abort, current_app, flash, redirect, request, session, url_for

from . import sites
from .security import actor_name, audit
from .db import RESIDENT_CATEGORIES, fmt, get_db, now

HD_CATEGORY = "home_detention_resident"
IN_HOUSE = "in_house_resident"
KINDS = {"call_in": "Resident call-in", "check_in": "Monitor check-in"}
# How the location was verified on a call-in.
CALL_IN_METHODS = ["Caller ID matches approved phone", "Called back on approved phone",
                   "GPS / electronic monitoring", "Video call", "Other"]
# How the monitor checked on the resident.
CHECK_IN_METHODS = ["Phone call to resident", "Home visit", "In-person visit", "GPS / electronic monitoring", "Video call", "Other"]
METHODS = {"call_in": CALL_IN_METHODS, "check_in": CHECK_IN_METHODS}
# The In House Call Log: In House Residents calling in, or checked on, while they're out.
IN_HOUSE_METHODS = {"call_in": CALL_IN_METHODS,
                    "check_in": [m for m in CHECK_IN_METHODS if m != "Home visit"]}
LOCATION_RESULTS = {"VERIFIED": "Location verified", "UNVERIFIED": "Location not verified"}
# Did the check-in reach the resident? (Stored as REACHED / NO_CONTACT.)
CONTACT_RESULTS = {"REACHED": "Successful call", "NO_CONTACT": "Unsuccessful call"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def is_flagged(row):
    return row["location_result"] == "UNVERIFIED" or row["contact_result"] == "NO_CONTACT"


def system_events(lo, hi, emp_sql, emp_arg):
    """Call-ins and check-ins as Log Book timeline rows."""
    events = []
    for c in get_db().execute(f"""SELECT c.*, e.name, e.category FROM hd_calls c JOIN employees e ON e.id = c.employee_id
                                  WHERE c.ts BETWEEN ? AND ? AND c.voided_at IS NULL{emp_sql}""", (lo, hi, *emp_arg)):
        parts = [c["method"]]
        if c["contact_result"]:
            parts.append(CONTACT_RESULTS[c["contact_result"]])
        if c["location"]:
            parts.append(f"at {c['location']}")
        parts.append(LOCATION_RESULTS.get(c["location_result"], "location not checked"))
        events.append({"ts": c["ts"], "kind": "hd", "label": KINDS[c["kind"]], "name": c["name"],
                       "category": c["category"], "details": " · ".join(parts), "by": c["created_by"],
                       "flag": is_flagged(c)})
    return events


def residents():
    where, args = sites.scope("location_id")
    return get_db().execute(
        f"SELECT id, name, active, location_id FROM employees WHERE category = ?{where} "
        "ORDER BY active DESC, name COLLATE NOCASE", (HD_CATEGORY, *args)).fetchall()


def summary(people):
    """Last contact per active resident, and who needs attention."""
    hours = current_app.config["HD_CONTACT_HOURS"]
    cutoff = fmt(now() - timedelta(hours=hours))
    out = []
    for r in people:
        if not r["active"]:
            continue
        last = {k: get_db().execute(
            "SELECT * FROM hd_calls WHERE employee_id = ? AND kind = ? AND voided_at IS NULL "
            "ORDER BY ts DESC, id DESC LIMIT 1", (r["id"], k)).fetchone() for k in KINDS}
        reached = get_db().execute(
            "SELECT MAX(ts) FROM hd_calls WHERE employee_id = ? AND voided_at IS NULL "
            "AND (contact_result IS NULL OR contact_result = 'REACHED')", (r["id"],)).fetchone()[0]
        latest = max((x for x in last.values() if x), key=lambda x: (x["ts"], x["id"]), default=None)
        problems = []
        if not reached or reached < cutoff:
            problems.append(f"Not reached in {hours} h" if reached else "Never reached")
        if latest is not None and is_flagged(latest):
            problems.append("Last check: " + ("unsuccessful call" if latest["contact_result"] == "NO_CONTACT"
                                              else "location not verified"))
        out.append({"id": r["id"], "name": r["name"], "call_in": last["call_in"],
                    "check_in": last["check_in"], "reached": reached, "problems": problems})
    out.sort(key=lambda s: (not s["problems"], s["reached"] or "", s["name"].lower()))
    return out


def register(app, staff_required, current_staff):

    # Old addresses (bookmarks, open pages) keep working: pages go to the Call Log, forms still save.
    @app.get("/home-detention")
    @app.get("/accountability/home-detention")
    def home_detention():
        args = request.args.to_dict()
        if args.get("kind"):
            args["type"] = args.pop("kind")
        return redirect(url_for("call_log", **args), code=301)

    @app.post("/home-detention")
    def home_detention_add_old():
        return redirect(url_for("home_detention_add"), code=308)

    @app.post("/home-detention/<int:call_id>/void")
    def home_detention_void_old(call_id):
        return redirect(url_for("home_detention_void", call_id=call_id), code=308)

    @app.post("/accountability/home-detention")
    @staff_required
    def home_detention_add():
        f = request.form
        # The In House Call Log's form saves here too, for In House Residents only. On the main Call Log,
        # check-ins are for every resident and call-ins for Home Detention Residents.
        in_house = f.get("log") == "in_house"
        page = "in_house_calls" if in_house else "call_log"
        methods = IN_HOUSE_METHODS if in_house else METHODS
        kind = f.get("kind", "")
        date, time = f.get("date", "").strip(), f.get("time", "").strip()
        method = f.get("method", "")
        location = f.get("location", "").strip()[:200]
        phone = f.get("phone", "").strip()[:40]
        note = f.get("note", "").strip()[:2000]
        loc_result = f.get("location_result", "") or None
        contact = f.get("contact_result", "") or None
        emp_id = f.get("employee_id", type=int)
        try:
            ts = fmt(datetime.strptime(f"{date}T{time}", "%Y-%m-%dT%H:%M")) if _HHMM.match(time) else None
        except ValueError:
            ts = None

        errors = []
        if kind not in KINDS:
            errors.append("Pick call-in or monitor check-in.")
        if not ts:
            errors.append("Enter a date and a 24-hour time (HH:MM).")
        elif ts > fmt(now() + timedelta(minutes=5)):
            errors.append("The time can't be in the future.")
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone() if emp_id else None
        allowed = (IN_HOUSE,) if in_house else RESIDENT_CATEGORIES if kind == "check_in" else (HD_CATEGORY,)
        if emp is None or emp["category"] not in allowed or not sites.in_scope(emp["location_id"]):
            errors.append("Pick an In House Resident." if in_house else
                          "Pick an In House or Home Detention Resident." if kind == "check_in" else
                          "Pick a Home Detention Resident.")
        if kind in KINDS and method not in methods[kind]:
            errors.append("Pick how the location was verified." if kind == "call_in"
                          else "Pick how you checked on the resident.")
        if loc_result is not None and loc_result not in LOCATION_RESULTS:
            errors.append("Invalid location result.")
        if kind == "call_in":
            contact = None                       # they called us: contact was made
        elif kind == "check_in" and contact not in CONTACT_RESULTS:
            errors.append("Tick Successful call or Unsuccessful call.")
        if contact == "NO_CONTACT" and loc_result == "VERIFIED":
            errors.append("A location can't be verified when the call was unsuccessful.")
        if not loc_result and contact != "NO_CONTACT":
            errors.append("Tick Location verified or Location not verified.")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for(page, new=kind if kind in KINDS else None,
                                    resident=emp_id or None) + "#call-form")
        if contact == "NO_CONTACT":
            loc_result = "UNVERIFIED"

        by, at = actor_name(), fmt(now())
        site_id = emp["location_id"]
        cur = get_db().execute(
            """INSERT INTO hd_calls (kind, employee_id, ts, method, phone, location, location_result,
                                     contact_result, note, created_by, created_at, location_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (kind, emp_id, ts, method, phone, location, loc_result, contact, note, by, at, site_id))
        get_db().commit()
        audit("hd_call_added", "hd_calls", cur.lastrowid,
              {"kind": kind, "employee_id": emp_id, "ts": ts, "method": method, "location": location,
               "location_result": loc_result, "contact_result": contact}, site_id=site_id)
        flash(f"{KINDS[kind]} logged for {emp['name']}.", "ok")
        return redirect(url_for(page))

    @app.post("/accountability/home-detention/<int:call_id>/void")
    def home_detention_void(call_id):
        if not session.get("admin"):
            abort(403)
        row = get_db().execute("SELECT location_id FROM hd_calls WHERE id = ?", (call_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        reason = request.form.get("reason", "").strip()[:300]
        if not reason:
            flash("Give a reason for voiding the entry.", "error")
        else:
            get_db().execute("UPDATE hd_calls SET voided_by = ?, voided_at = ?, void_reason = ? "
                             "WHERE id = ? AND voided_at IS NULL", (actor_name(), fmt(now()), reason, call_id))
            get_db().commit()
            audit("hd_call_voided", "hd_calls", call_id, {"reason": reason}, site_id=row["location_id"])
            flash("Entry voided. It stays in the log, struck through.", "ok")
        return redirect(request.referrer or url_for("call_log"))
