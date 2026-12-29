"""ETA log: when each resident who is offsite is expected back.

An entry opens for every resident Offsite punch. Its ETA comes from the resident's approved
movement plan for that day (the return-by time), if one matches. While the resident is out, the
ETA keeps following the plan: a plan approved, changed, cancelled or denied after they left
updates the entry, unless staff have extended the ETA by hand. Security Monitors and Case
Managers (and the admin) can mark an entry Verified and extend the ETA with a reason. The
entry closes when the resident scans Onsite again.
"""
import re
from datetime import datetime, timedelta
from functools import wraps

from flask import (abort, flash, has_request_context, jsonify, redirect, render_template, request, session,
                   url_for)

# Who sees the overdue alert on the kiosk (plus the admin).
ALERT_CATEGORIES = ("security_monitor", "administrative")

from . import sites
from .security import actor_name, audit
from .db import RESIDENT_CATEGORIES, fmt, get_db, now, parse

ETA_CATEGORIES = ("security_monitor", "administrative")
# Entries whose Offsite scan was voided (the departure didn't happen) are left out.
_NOT_VOIDED = "l.out_punch_id NOT IN (SELECT id FROM punches WHERE voided_at IS NOT NULL)"
# Archived people have left the program: their last departure stays in the history but is never overdue.
_CURRENT = "e.archived_at IS NULL"
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def find_plan(employee_id, left_at):
    """The approved movement plan covering a departure: same day, return-by still ahead,
    leave time closest to when they actually left."""
    day, hm = left_at[:10], left_at[11:16]
    plans = get_db().execute(
        """SELECT * FROM movement_plans WHERE employee_id = ? AND plan_date = ?
           AND status = 'APPROVED' AND return_time > ?""", (employee_id, day, hm)).fetchall()
    if not plans:
        return None

    def gap(p):
        dep = int(p["depart_time"][:2]) * 60 + int(p["depart_time"][3:])
        return abs(dep - (int(hm[:2]) * 60 + int(hm[3:])))
    return min(plans, key=gap)


def sync():
    """Bring the log up to date with punches. Opens an entry for each resident Offsite punch
    and closes it once the resident has scanned Onsite again."""
    db = get_db()
    marks = ",".join("?" * len(RESIDENT_CATEGORIES))
    # Every resident Offsite scan gets an entry, including trips that were already over by the
    # time this ran (left and came back between two syncs), so reports see every departure.
    out_now = db.execute(
        f"""SELECT p.id AS punch_id, p.employee_id, p.ts FROM punches p
            JOIN employees e ON e.id = p.employee_id
            WHERE p.direction = 'OUT' AND p.voided_at IS NULL AND e.category IN ({marks})
              AND NOT EXISTS (SELECT 1 FROM eta_log l WHERE l.out_punch_id = p.id)
            ORDER BY p.ts""",
        RESIDENT_CATEGORIES).fetchall()
    for r in out_now:
        plan = find_plan(r["employee_id"], r["ts"])
        eta = f"{plan['plan_date']}T{plan['return_time']}:00" if plan else None
        db.execute("""INSERT INTO eta_log (employee_id, out_punch_id, left_at, plan_id, original_eta, eta)
                      VALUES (?, ?, ?, ?, ?, ?)""",
                   (r["employee_id"], r["punch_id"], r["ts"], plan["id"] if plan else None, eta, eta))
    for r in db.execute("SELECT id, employee_id, left_at FROM eta_log WHERE returned_at IS NULL").fetchall():
        back = db.execute("""SELECT ts FROM punches WHERE employee_id = ? AND direction = 'IN' AND ts > ?
                             AND voided_at IS NULL ORDER BY ts LIMIT 1""", (r["employee_id"], r["left_at"])).fetchone()
        if back:
            db.execute("UPDATE eta_log SET returned_at = ? WHERE id = ?", (back["ts"], r["id"]))
    db.commit()
    match_plans()


def match_plans():
    """Keep each open entry's ETA equal to the return-by time of the resident's approved movement
    plan, so plans approved, edited, cancelled or denied after the resident left are picked up.
    Entries that staff extended by hand keep their ETA; returned entries are history and stay."""
    db = get_db()
    open_rows = db.execute(
        f"""SELECT l.*, e.location_id FROM eta_log l JOIN employees e ON e.id = l.employee_id
            WHERE l.returned_at IS NULL AND {_NOT_VOIDED}
              AND NOT EXISTS (SELECT 1 FROM eta_extensions x WHERE x.eta_id = l.id)""").fetchall()
    changed = []
    for r in open_rows:
        plan = find_plan(r["employee_id"], r["left_at"])
        if plan is None and r["plan_id"] is None:
            continue                                   # never had a plan: nothing to follow
        eta = f"{plan['plan_date']}T{plan['return_time']}:00" if plan else None
        plan_id = plan["id"] if plan else None
        if (plan_id, eta) == (r["plan_id"], r["eta"]):
            continue
        db.execute("UPDATE eta_log SET plan_id = ?, original_eta = ?, eta = ? WHERE id = ?",
                   (plan_id, eta, eta, r["id"]))
        changed.append((r, plan_id, eta))
    if not changed:
        return
    db.commit()
    if has_request_context():
        for r, plan_id, eta in changed:
            audit("eta_plan_matched", "eta_log", r["id"],
                  {"plan_id": plan_id, "eta": eta, "before": {"plan_id": r["plan_id"], "eta": r["eta"]}},
                  site_id=r["location_id"], who=("system", None, "System (movement plan)"))


def overdue_list(site_id=None):
    """Residents past their ETA (at one site, or all), most overdue first, ready to send as JSON."""
    sync()
    current = now()
    rows = get_db().execute(
        f"""SELECT l.id, l.eta, l.verified, e.name, e.category FROM eta_log l
           JOIN employees e ON e.id = l.employee_id
           WHERE l.returned_at IS NULL AND l.eta IS NOT NULL AND l.eta < ? AND {_NOT_VOIDED} AND {_CURRENT}
           {"AND e.location_id = ?" if site_id else ""} ORDER BY l.eta""",
        (fmt(current), site_id) if site_id else (fmt(current),)).fetchall()
    return [{"id": r["id"], "name": r["name"], "eta": r["eta"], "verified": bool(r["verified"]),
             "minutes_late": int((current - parse(r["eta"])).total_seconds() // 60)} for r in rows]


def can_see_alert(staff):
    return bool(session.get("admin")) or bool(staff and staff["category"] in ALERT_CATEGORIES)


def overdue_count(site_id=None):
    sync()
    return get_db().execute(
        f"""SELECT COUNT(*) FROM eta_log l JOIN employees e ON e.id = l.employee_id
            WHERE l.returned_at IS NULL AND l.eta IS NOT NULL AND l.eta < ? AND {_NOT_VOIDED} AND {_CURRENT}
            {"AND e.location_id = ?" if site_id else ""}""",
        (fmt(now()), site_id) if site_id else (fmt(now()),)).fetchone()[0]


def register(app, current_staff):

    def allowed():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in ETA_CATEGORIES)

    def eta_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not (current_staff() or session.get("admin")):
                return redirect(url_for("login", next=request.path))
            if not allowed():
                abort(403)
            return view(*a, **kw)
        return wrapped

    who = actor_name

    @app.context_processor
    def _eta_ctx():
        return {"eta_categories": ETA_CATEGORIES}

    def rows(where, args, order):
        site_where, site_args = sites.scope("e.location_id")
        return get_db().execute(
            f"""SELECT l.*, e.name, e.category, e.location_id, m.destination, m.purpose, m.contact_phone,
                       (SELECT COUNT(*) FROM eta_extensions x WHERE x.eta_id = l.id) AS extensions
                FROM eta_log l JOIN employees e ON e.id = l.employee_id
                LEFT JOIN movement_plans m ON m.id = l.plan_id
                WHERE {where} AND {_NOT_VOIDED}{site_where} ORDER BY {order} LIMIT 2000""",
            (*args, *site_args)).fetchall()

    @app.get("/api/overdue")
    def api_overdue():
        """Overdue residents for the kiosk banner. Security Monitors, Administrative / Case Managers and the admin only."""
        staff = current_staff()
        if not can_see_alert(staff):
            return jsonify({"error": "Sign in as a Security Monitor or Administrative / Case Manager to see overdue alerts."}), 403
        if session.get("admin"):
            # The admin's kiosk shows that kiosk's site (?site=<code>), else the site they're viewing.
            site = sites.site_by_code(request.args.get("site")) if request.args.get("site") else None
            site_id = site["id"] if site else sites.current_site_id()
        else:
            site_id = staff["location_id"]                      # staff only ever see their own site
        return jsonify({"overdue": overdue_list(site_id), "eta_url": url_for("eta_log")})

    @app.get("/eta")
    @eta_required
    def eta_log():
        sync()
        current = fmt(now())
        # Overdue first, then no ETA, then everyone else by soonest ETA. `current` is our own
        # timestamp string, never user input.
        out = rows(f"l.returned_at IS NULL AND {_CURRENT}", (),
                   f"CASE WHEN l.eta < '{current}' THEN 0 WHEN l.eta IS NULL THEN 1 ELSE 2 END, l.eta, l.left_at")
        emp_id = request.args.get("employee", type=int)
        start = request.args.get("start") or (now() - timedelta(days=6)).strftime("%Y-%m-%d")
        end = request.args.get("end") or now().strftime("%Y-%m-%d")
        where, args = ["l.returned_at IS NOT NULL", "l.left_at >= ?", "l.left_at <= ?"], \
            [start + "T00:00:00", end + "T23:59:59"]
        if emp_id:
            where.append("l.employee_id = ?")
            args.append(emp_id)
        returned = rows(" AND ".join(where), args, "l.returned_at DESC")
        ids = [r["id"] for r in out] + [r["id"] for r in returned]
        history = {}
        if ids:
            for x in get_db().execute(
                    f"SELECT * FROM eta_extensions WHERE eta_id IN ({','.join('?' * len(ids))}) ORDER BY at",
                    ids):
                history.setdefault(x["eta_id"], []).append(x)
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        site_where, site_args = sites.scope("location_id")
        residents = get_db().execute(
            f"SELECT id, name FROM employees WHERE category IN ({marks}){site_where} ORDER BY name COLLATE NOCASE",
            (*RESIDENT_CATEGORIES, *site_args)).fetchall()
        return render_template("eta.html", out=out, returned=returned, history=history, now_ts=current,
                               residents=residents, f={"employee": emp_id, "start": start, "end": end},
                               today=now().strftime("%Y-%m-%d"))

    def get_entry(entry_id):
        row = get_db().execute("""SELECT l.*, e.location_id FROM eta_log l JOIN employees e ON e.id = l.employee_id
                                  WHERE l.id = ?""", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        return row

    @app.post("/eta/<int:entry_id>/verify")
    @eta_required
    def eta_verify(entry_id):
        entry = get_entry(entry_id)
        verified = 1 if request.form.get("verified") == "1" else 0
        by, at = who(), fmt(now())
        get_db().execute("UPDATE eta_log SET verified = ?, verified_by = ?, verified_at = ? WHERE id = ?",
                         (verified, by, at, entry_id))
        get_db().commit()
        audit("eta_verified", "eta_log", entry_id, {"verified": bool(verified)}, site_id=entry["location_id"])
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "verified": bool(verified), "by": by, "at": at})
        return redirect(url_for("eta_log"))

    @app.post("/eta/<int:entry_id>/extend")
    @eta_required
    def eta_extend(entry_id):
        entry = get_entry(entry_id)
        date = request.form.get("date", "").strip()
        time = request.form.get("time", "").strip()
        reason = request.form.get("reason", "").strip()[:300]
        try:
            new_eta = fmt(datetime.strptime(f"{date}T{time}", "%Y-%m-%dT%H:%M")) if _HHMM.match(time) else None
        except ValueError:
            new_eta = None
        if entry["returned_at"]:
            flash("This resident is already back onsite.", "error")
        elif not new_eta:
            flash("Enter a date and a 24-hour time (HH:MM) for the new ETA.", "error")
        elif not reason:
            flash("Give a reason for the change.", "error")
        elif new_eta <= entry["left_at"]:
            flash("The ETA must be after the time they left.", "error")
        elif entry["eta"] and new_eta <= entry["eta"]:
            flash("To extend, pick a time later than the current ETA.", "error")
        else:
            by, at = who(), fmt(now())
            db = get_db()
            db.execute("""INSERT INTO eta_extensions (eta_id, old_eta, new_eta, reason, by_name, at)
                          VALUES (?, ?, ?, ?, ?, ?)""", (entry_id, entry["eta"], new_eta, reason, by, at))
            db.execute("UPDATE eta_log SET eta = ? WHERE id = ?", (new_eta, entry_id))
            db.commit()
            audit("eta_extended", "eta_log", entry_id, {"old": entry["eta"], "new": new_eta, "reason": reason},
                  site_id=entry["location_id"])
            flash(f"ETA {'extended' if entry['eta'] else 'set'} to {parse(new_eta).strftime('%a %b %d %H:%M')}.", "ok")
        return redirect(url_for("eta_log"))
