"""Reports for the RRM (BOP Residential Reentry Manager) and facility management.

- Daily accountability report: one site, one day. Population, every scheduled and extra count,
  departures and returns (late ones flagged), BA/UA results, Secondary Log flags, incidents and
  unaccounted cases. Printable, with signature lines.
- Resident summary: every resident over a date range, one line each, with the numbers an RRM
  usually asks about. Printable and CSV.
- Resident activity: one resident's full record over a date range.

Who can see them: the admin, Administrative staff and Case Managers.
"""
import csv
import io
from datetime import datetime, timedelta
from functools import wraps

from flask import Response, abort, redirect, render_template, request, session, url_for

from . import accountability, eta, sites
from .call_log import ALL_ENTRIES_SQL, ENTRY_TYPE
from .db import CATEGORY_LABELS, RESIDENT_CATEGORIES, SECONDARY_TYPES, fmt, get_db, now, parse
from .security import actor_name, audit

REPORT_CATEGORIES = ("administrative", "case_manager")
_NOT_VOIDED = "l.out_punch_id NOT IN (SELECT id FROM punches WHERE voided_at IS NOT NULL)"
# Secondary Log results that are flagged (contraband found, call not verified).
_FLAGGED = " OR ".join(f"(s.kind = '{k}' AND s.result = '{t['flag']}')"
                       for k, t in {**SECONDARY_TYPES, "official_call": ENTRY_TYPE}.items())


def _day(value, default):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return default


def daily(site, day):
    """Everything for the daily accountability report."""
    db = get_db()
    eta.sync()
    d, sid = f"{day:%Y-%m-%d}", site["id"]
    rmarks = ",".join("?" * len(RESIDENT_CATEGORIES))
    population = {k: db.execute("SELECT COUNT(*) FROM employees WHERE active = 1 AND category = ? AND location_id = ?",
                                (k, sid)).fetchone()[0] for k in RESIDENT_CATEGORIES}
    slots = accountability.schedule(site, day)
    extra = db.execute("SELECT * FROM counts WHERE location_id = ? AND scheduled_for IS NULL AND completed_at LIKE ? "
                       "ORDER BY completed_at", (sid, d + "%")).fetchall()
    moves = db.execute(
        f"""SELECT l.*, e.name, m.destination, m.purpose FROM eta_log l
            JOIN employees e ON e.id = l.employee_id LEFT JOIN movement_plans m ON m.id = l.plan_id
            WHERE e.location_id = ? AND {_NOT_VOIDED}
              AND (l.left_at LIKE ? OR l.returned_at LIKE ? OR (l.left_at < ? AND (l.returned_at IS NULL OR l.returned_at > ?)))
            ORDER BY l.left_at""", (sid, d + "%", d + "%", d, d + "T23:59:59")).fetchall()
    end_of_day = fmt(datetime.combine(day, datetime.max.time()).replace(microsecond=0))
    moves = [{**dict(m),
              "late": int((parse(m["returned_at"]) - parse(m["eta"])).total_seconds() // 60)
              if m["eta"] and m["returned_at"] and m["returned_at"] > m["eta"] else 0,
              "out_at_end": not m["returned_at"] or m["returned_at"] > end_of_day} for m in moves]
    tests = db.execute(
        f"""SELECT p.*, e.name FROM punches p JOIN employees e ON e.id = p.employee_id
            WHERE e.location_id = ? AND e.category IN ({rmarks}) AND p.voided_at IS NULL AND p.ts LIKE ?
              AND (p.ba_result IS NOT NULL OR p.ua_result IS NOT NULL) ORDER BY p.ts""",
        (sid, *RESIDENT_CATEGORIES, d + "%")).fetchall()
    secondary = db.execute(
        f"""SELECT s.*, e.name, ({_FLAGGED}) AS flagged FROM {ALL_ENTRIES_SQL} s JOIN employees e ON e.id = s.employee_id
            WHERE e.location_id = ? AND s.voided_at IS NULL AND s.ts LIKE ? ORDER BY s.ts""",
        (sid, d + "%")).fetchall()
    incidents = db.execute("SELECT * FROM incidents WHERE location_id = ? AND occurred_at LIKE ? ORDER BY occurred_at",
                           (sid, d + "%")).fetchall()
    cases = db.execute(
        """SELECT u.*, e.name FROM unaccounted u JOIN employees e ON e.id = u.employee_id
           WHERE u.location_id = ? AND u.discovered_at <= ? AND (u.closed_at IS NULL OR u.closed_at >= ?)
           ORDER BY u.discovered_at""", (sid, end_of_day, d)).fetchall()
    return {
        "population": population, "slots": slots, "extra": extra, "moves": moves, "tests": tests,
        "secondary": secondary, "incidents": incidents, "cases": cases,
        "totals": {
            "counts_done": sum(1 for s in slots if s["status"] == "done") + len(extra),
            "counts_missed": sum(1 for s in slots if s["status"] == "missed"),
            "departures": sum(1 for m in moves if m["left_at"].startswith(d)),
            "late": sum(1 for m in moves if m["late"]),
            "no_plan": sum(1 for m in moves if m["left_at"].startswith(d) and not m["plan_id"]),
            "out_at_end": sum(1 for m in moves if m["out_at_end"]),
            "positives": sum(1 for t in tests if "POS" in (t["ba_result"], t["ua_result"])),
            "flags": sum(1 for s in secondary if s["flagged"]),
            "incidents": len(incidents), "cases": len(cases),
        },
    }


SUMMARY_COLUMNS = [
    ("departures", "Departures"), ("no_plan", "Left without approved plan"), ("late", "Late returns"),
    ("late_minutes", "Minutes late (total)"), ("unaccounted", "Unaccounted at a count"), ("cases", "Unaccounted cases"),
    ("escapes", "Escapes reported"), ("ba_tests", "BA tests"), ("ba_pos", "BA positive"), ("ua_tests", "UA tests"),
    ("ua_pos", "UA positive"), ("flags", "Secondary Log flags"), ("incidents", "Incidents"),
]


def summary(start, end, site_id=None):
    """One row per resident (in scope) for the date range."""
    s, e = f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}T23:59:59"
    site_sql = " AND r.location_id = ?" if site_id else ""
    return get_db().execute(
        f"""SELECT r.id, r.name, r.category, r.location_id, r.active,
              (SELECT COUNT(*) FROM eta_log l WHERE l.employee_id = r.id AND l.left_at BETWEEN :s AND :e
                 AND {_NOT_VOIDED}) AS departures,
              (SELECT COUNT(*) FROM eta_log l WHERE l.employee_id = r.id AND l.left_at BETWEEN :s AND :e
                 AND l.plan_id IS NULL AND {_NOT_VOIDED}) AS no_plan,
              (SELECT COUNT(*) FROM eta_log l WHERE l.employee_id = r.id AND l.left_at BETWEEN :s AND :e
                 AND l.eta IS NOT NULL AND COALESCE(l.returned_at, :now) > l.eta AND {_NOT_VOIDED}) AS late,
              (SELECT COALESCE(CAST(SUM((julianday(COALESCE(l.returned_at, :now)) - julianday(l.eta)) * 1440) AS INTEGER), 0)
                 FROM eta_log l WHERE l.employee_id = r.id AND l.left_at BETWEEN :s AND :e
                 AND l.eta IS NOT NULL AND COALESCE(l.returned_at, :now) > l.eta AND {_NOT_VOIDED}) AS late_minutes,
              (SELECT COUNT(*) FROM count_entries ce JOIN counts c ON c.id = ce.count_id WHERE ce.employee_id = r.id
                 AND ce.status = 'UNACCOUNTED' AND c.completed_at BETWEEN :s AND :e) AS unaccounted,
              (SELECT COUNT(*) FROM unaccounted u WHERE u.employee_id = r.id AND u.discovered_at BETWEEN :s AND :e) AS cases,
              (SELECT COUNT(*) FROM unaccounted u WHERE u.employee_id = r.id AND u.escape_declared_at BETWEEN :s AND :e) AS escapes,
              (SELECT COUNT(*) FROM punches p WHERE p.employee_id = r.id AND p.voided_at IS NULL AND p.ts BETWEEN :s AND :e
                 AND p.ba_result IS NOT NULL) AS ba_tests,
              (SELECT COUNT(*) FROM punches p WHERE p.employee_id = r.id AND p.voided_at IS NULL AND p.ts BETWEEN :s AND :e
                 AND p.ba_result = 'POS') AS ba_pos,
              (SELECT COUNT(*) FROM punches p WHERE p.employee_id = r.id AND p.voided_at IS NULL AND p.ts BETWEEN :s AND :e
                 AND p.ua_result IS NOT NULL) AS ua_tests,
              (SELECT COUNT(*) FROM punches p WHERE p.employee_id = r.id AND p.voided_at IS NULL AND p.ts BETWEEN :s AND :e
                 AND p.ua_result = 'POS') AS ua_pos,
              (SELECT COUNT(*) FROM {ALL_ENTRIES_SQL} s WHERE s.employee_id = r.id AND s.voided_at IS NULL
                 AND s.ts BETWEEN :s AND :e AND ({_FLAGGED})) AS flags,
              (SELECT COUNT(*) FROM incident_people ip JOIN incidents i ON i.id = ip.incident_id
                 WHERE ip.employee_id = r.id AND i.occurred_at BETWEEN :s AND :e) AS incidents
            FROM employees r
            WHERE r.category IN ({",".join(f":c{i}" for i in range(len(RESIDENT_CATEGORIES)))}){site_sql.replace("?", ":site")}
              AND (r.active = 1 OR EXISTS (SELECT 1 FROM punches p WHERE p.employee_id = r.id AND p.ts BETWEEN :s AND :e))
            ORDER BY r.name COLLATE NOCASE""",
        {"s": s, "e": e, "now": fmt(now()), "site": site_id,
         **{f"c{i}": c for i, c in enumerate(RESIDENT_CATEGORIES)}}).fetchall()


def resident_activity(emp_id, start, end):
    db = get_db()
    s, e = f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}T23:59:59"
    return {
        "moves": db.execute(
            f"""SELECT l.*, m.destination, m.purpose FROM eta_log l LEFT JOIN movement_plans m ON m.id = l.plan_id
                WHERE l.employee_id = ? AND l.left_at BETWEEN ? AND ? AND {_NOT_VOIDED} ORDER BY l.left_at""",
            (emp_id, s, e)).fetchall(),
        "plans": db.execute("SELECT * FROM movement_plans WHERE employee_id = ? AND plan_date BETWEEN ? AND ? "
                            "ORDER BY plan_date, depart_time", (emp_id, s, e[:10])).fetchall(),
        "tests": db.execute("""SELECT * FROM punches WHERE employee_id = ? AND voided_at IS NULL AND ts BETWEEN ? AND ?
                               AND (ba_result IS NOT NULL OR ua_result IS NOT NULL) ORDER BY ts""",
                            (emp_id, s, e)).fetchall(),
        "secondary": db.execute(f"""SELECT s.*, ({_FLAGGED}) AS flagged FROM {ALL_ENTRIES_SQL} s WHERE s.employee_id = ?
                                    AND s.voided_at IS NULL AND s.ts BETWEEN ? AND ? ORDER BY s.ts""",
                                (emp_id, s, e)).fetchall(),
        "counts": db.execute("""SELECT ce.*, c.completed_at, c.scheduled_for FROM count_entries ce
                                JOIN counts c ON c.id = ce.count_id WHERE ce.employee_id = ? AND ce.status != 'PRESENT'
                                AND c.completed_at BETWEEN ? AND ? ORDER BY c.completed_at""", (emp_id, s, e)).fetchall(),
        "cases": db.execute("SELECT * FROM unaccounted WHERE employee_id = ? AND discovered_at BETWEEN ? AND ? "
                            "ORDER BY discovered_at", (emp_id, s, e)).fetchall(),
        "incidents": db.execute("""SELECT i.* FROM incidents i JOIN incident_people ip ON ip.incident_id = i.id
                                   WHERE ip.employee_id = ? AND i.occurred_at BETWEEN ? AND ? ORDER BY i.occurred_at""",
                                (emp_id, s, e)).fetchall(),
    }


def register(app, current_staff):

    def reports_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            staff = current_staff()
            if not (staff or session.get("admin")):
                return redirect(url_for("staff_login", next=request.full_path))
            if not (session.get("admin") or staff["category"] in REPORT_CATEGORIES):
                abort(403)
            return view(*a, **kw)
        return wrapped

    @app.context_processor
    def _reports_ctx():
        return {"report_categories": REPORT_CATEGORIES}

    def report_range():
        today = now().date()
        end = _day(request.args.get("end"), today)
        start = _day(request.args.get("start"), end.replace(day=1))
        if start > end:
            start, end = end, start
        return start, end

    def pick_site():
        """The site for a one-site report: the current site, or ?site= for the admin viewing all."""
        sid = sites.current_site_id() or request.args.get("site", type=int)
        if not sid:
            active = sites.all_sites(active_only=True)
            sid = active[0]["id"] if len(active) == 1 else None
        site = sites.get_site(sid) if sid else None
        if site:
            sites.require(site["id"])
        return site

    @app.get("/reports")
    @reports_required
    def reports():
        start, end = report_range()
        return render_template("reports/index.html", today=now().strftime("%Y-%m-%d"), start=start, end=end,
                               residents=summary(start, end, sites.current_site_id()))

    @app.get("/reports/daily")
    @reports_required
    def report_daily():
        day = _day(request.args.get("date"), now().date())
        site = pick_site()
        if site is None:
            return render_template("reports/pick_site.html", day=day)
        data = daily(site, day)
        audit("report_viewed", "reports", "daily", {"date": f"{day:%Y-%m-%d}"}, site_id=site["id"])
        return render_template("reports/daily.html", site=site, day=day, d=data, generated=fmt(now()),
                               by=actor_name(), prev=day - timedelta(days=1), next=day + timedelta(days=1),
                               today=now().date())

    @app.get("/reports/residents")
    @reports_required
    def report_residents():
        start, end = report_range()
        rows = summary(start, end, sites.current_site_id())
        if request.args.get("format") == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            names = sites.names()
            w.writerow(["Resident", "Category", "Site", "Active", *[label for _, label in SUMMARY_COLUMNS]])
            for r in rows:
                w.writerow([r["name"], CATEGORY_LABELS.get(r["category"], r["category"]), names.get(r["location_id"], ""),
                            "Yes" if r["active"] else "No", *[r[k] for k, _ in SUMMARY_COLUMNS]])
            name = f"resident-summary-{start:%Y-%m-%d}-to-{end:%Y-%m-%d}.csv"
            audit("export", "reports", "residents", {"file": name}, site_id=sites.current_site_id())
            return Response(buf.getvalue(), mimetype="text/csv",
                            headers={"Content-Disposition": f"attachment; filename={name}"})
        audit("report_viewed", "reports", "residents", {"start": f"{start:%Y-%m-%d}", "end": f"{end:%Y-%m-%d}"},
              site_id=sites.current_site_id())
        return render_template("reports/residents.html", rows=rows, columns=SUMMARY_COLUMNS, start=start, end=end,
                               generated=fmt(now()), by=actor_name())

    @app.get("/reports/residents/<int:emp_id>")
    @reports_required
    def report_resident(emp_id):
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            abort(404)
        sites.require(emp["location_id"])
        start, end = report_range()
        audit("report_viewed", "reports", f"resident {emp_id}",
              {"start": f"{start:%Y-%m-%d}", "end": f"{end:%Y-%m-%d}"}, site_id=emp["location_id"])
        return render_template("reports/resident.html", emp=emp, start=start, end=end,
                               a=resident_activity(emp_id, start, end), generated=fmt(now()), by=actor_name(),
                               row=next((r for r in summary(start, end, emp["location_id"]) if r["id"] == emp_id), None),
                               columns=SUMMARY_COLUMNS)
