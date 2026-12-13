"""Resident accountability: headcounts and unaccounted resident (escape) cases. The Call Log
(call_log.py) and Home Detention (homedetention.py) are part of the same section.

Headcounts
    Each site has a list of scheduled count times (Sites -> Edit, or COUNT_TIMES). A count is due
    from 15 minutes before a scheduled time until COUNT_WINDOW_MINUTES after it, and missed after
    that. Staff count every active In House Resident of the site in person and mark each one
    Present, Out (authorized) or Unaccounted. The sheet shows what the scans say next to each name
    so differences stand out. Counts are never edited. Extra (unscheduled) counts can be done any
    time, for example a recount or an emergency count.

Unaccounted cases
    Marking a resident Unaccounted opens a case. Cases can also be opened from an overdue ETA Log
    entry or by hand. Opening a case files an incident report (Absconding / unaccounted for) and a
    Log Book entry. Staff record each search and notification step with its time, then either
    report an escape or close the case with the outcome. Every step is copied to the incident
    report as an addendum, so the report holds the whole timeline.
"""
import re
from datetime import datetime, timedelta

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for

from . import eta, homedetention, sites
from .db import RESIDENT_CATEGORIES, fmt, get_db, now, parse
from .security import actor_name, audit

COUNTED_CATEGORIES = ("in_house_resident",)       # who is on the count sheet
MARKS = {"PRESENT": "Present", "OUT": "Out, authorized", "UNACCOUNTED": "Unaccounted"}
SYSTEM = {"onsite": "Onsite", "offsite": "Offsite", "other_site": "Onsite at another site", "none": "No scans yet"}
EARLY_MINUTES = 15

# Search and notification steps for an unaccounted resident, in the usual order. Check them
# against your contract (Statement of Work) and local procedures and edit the wording here.
STEPS = [
    ("search", "Searched the building and grounds"),
    ("phone", "Called the resident's phone"),
    ("contacts", "Called the employer, movement plan destination or family"),
    ("supervisor", "Notified the facility director or supervisor on duty"),
    ("rrm", "Notified the RRM (BOP Residential Reentry Management office)"),
    ("usms", "Notified the U.S. Marshals Service"),
    ("police", "Notified local police"),
    ("uspo", "Notified the U.S. Probation Officer"),
    ("property", "Inventoried and secured the resident's property"),
]
STEP_LABELS = dict(STEPS)
OUTCOMES = ["Count error: the resident was present", "Located: on an authorized absence",
            "Returned to the facility", "Taken into custody", "Other (see notes)"]
CASE_STATUSES = {"OPEN": "Open: searching", "ESCAPE": "Escape reported", "CLOSED": "Closed"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# ------------------------------------------------------------------ schedule

def parse_times(text):
    """'08:00, 12:00 16:00' -> ['08:00', '12:00', '16:00']. Raises ValueError on a bad time."""
    out = set()
    for part in re.split(r"[,;\s]+", text or ""):
        if part:
            if not _HHMM.match(part):
                raise ValueError(part)
            out.add(part)
    return sorted(out)


def site_times(site):
    try:
        return parse_times(site["count_times"]) or parse_times(current_app.config["COUNT_TIMES"])
    except ValueError:
        return []


def _window():
    return timedelta(minutes=current_app.config["COUNT_WINDOW_MINUTES"])


def _first_count(site_id):
    return get_db().execute("SELECT MIN(started_at) FROM counts WHERE location_id = ?", (site_id,)).fetchone()[0]


def schedule(site, day):
    """The scheduled counts of one site on one day (a date), each with its status:
    done, due, upcoming, missed, or untracked (before the site's first count)."""
    done = {r["scheduled_for"]: r for r in get_db().execute(
        "SELECT * FROM counts WHERE location_id = ? AND scheduled_for LIKE ?",
        (site["id"], f"{day:%Y-%m-%d}T%"))}
    first = _first_count(site["id"])
    current, early, win = now(), timedelta(minutes=EARLY_MINUTES), _window()
    out = []
    for t in site_times(site):
        slot = datetime.strptime(f"{day:%Y-%m-%d}T{t}", "%Y-%m-%dT%H:%M")
        key = fmt(slot)
        count = done.get(key)
        if count:
            status = "done"
        elif current < slot - early:
            status = "upcoming"
        elif current <= slot + win:
            status = "due"
        elif first and fmt(slot + win) >= first:
            status = "missed"
        else:
            status = "untracked"
        out.append({"slot": slot, "key": key, "time": t, "status": status, "count": count,
                    "until": slot + win})
    return out


def _counted_residents(site_id):
    marks = ",".join("?" * len(COUNTED_CATEGORIES))
    return get_db().execute(f"SELECT COUNT(*) FROM employees WHERE active = 1 AND category IN ({marks}) "
                            "AND location_id = ?", (*COUNTED_CATEGORIES, site_id)).fetchone()[0]


def alerts(site_id=None):
    """Counts due now, missed counts not yet followed by another count, and open cases."""
    site_list = [sites.get_site(site_id)] if site_id else sites.all_sites(active_only=True)
    current = now()
    due, missed = [], []
    for site in site_list:
        if not site or not site["active"] or not _counted_residents(site["id"]):
            continue
        last = get_db().execute("SELECT MAX(started_at) FROM counts WHERE location_id = ?",
                                (site["id"],)).fetchone()[0]
        for day in (current.date() - timedelta(days=1), current.date()):
            for s in schedule(site, day):
                if s["status"] == "due":
                    due.append({"site": site, **s})
                elif s["status"] == "missed" and (not last or last < s["key"]) \
                        and s["slot"] >= current - timedelta(hours=24):
                    missed.append({"site": site, **s})
    return {"due": due, "missed": missed, "cases": open_cases(site_id)}


def open_cases(site_id=None):
    return get_db().execute(
        f"""SELECT u.*, e.name FROM unaccounted u JOIN employees e ON e.id = u.employee_id
            WHERE u.status != 'CLOSED' {"AND u.location_id = ?" if site_id else ""}
            ORDER BY u.discovered_at""", (site_id,) if site_id else ()).fetchall()


# ------------------------------------------------------------------ count sheet

def roster(site_id):
    """Active In House Residents of a site, with what their latest scan says, in room and bed order."""
    from . import beds                    # imported here: beds imports this module
    eta.sync()
    beds.sync()
    housing = beds.housing(site_id)
    marks = ",".join("?" * len(COUNTED_CATEGORIES))
    rows = get_db().execute(
        f"""SELECT e.id, e.name, e.category, p.direction, p.ts, p.location_id AS at_site,
                   l.id AS eta_id, l.eta, m.destination,
                   (SELECT id FROM unaccounted u WHERE u.employee_id = e.id AND u.status != 'CLOSED') AS case_id
            FROM employees e
            LEFT JOIN punches p ON p.id = (SELECT id FROM punches WHERE employee_id = e.id AND voided_at IS NULL
                                           ORDER BY ts DESC, id DESC LIMIT 1)
            LEFT JOIN eta_log l ON l.out_punch_id = p.id
            LEFT JOIN movement_plans m ON m.id = l.plan_id
            WHERE e.active = 1 AND e.category IN ({marks}) AND e.location_id = ?
            ORDER BY e.name COLLATE NOCASE""", (*COUNTED_CATEGORIES, site_id)).fetchall()
    current = fmt(now())
    out = []
    for r in rows:
        if not r["direction"]:
            system = "none"
        elif r["direction"] == "OUT":
            system = "offsite"
        else:
            system = "onsite" if r["at_site"] == site_id else "other_site"
        out.append({**dict(r), **housing[r["id"]], "system": system,
                    "overdue": bool(system == "offsite" and r["eta"] and r["eta"] < current)})
    # Room by room, the way a count is walked. People with no bed come last, by name.
    out.sort(key=lambda r: (not r["room"], beds.natural(r["room"]), beds.natural(r["bed"])))
    return out


COUNT_TIME_BACK_HOURS = 12        # how far back staff can set a count's time


def match_slot(site, started):
    """The scheduled count a count started at `started` covers, if any and not already done."""
    early, win = timedelta(minutes=EARLY_MINUTES), _window()
    for day in (started.date() - timedelta(days=1), started.date(), started.date() + timedelta(days=1)):
        for s in schedule(site, day):
            if s["count"] is None and s["slot"] - early <= started <= s["slot"] + win:
                return s["key"]
    return None


def mismatches(entries):
    """Differences between what staff saw and what the scans say."""
    out = []
    for e in entries:
        if e["status"] == "PRESENT" and e["system_status"] != "onsite":
            out.append((e, f"Marked present, but the scans say {SYSTEM[e['system_status']].lower()}. "
                           "Have them scan Onsite, or add a manual punch."))
        elif e["status"] == "OUT" and e["system_status"] in ("onsite", "none"):
            out.append((e, "Marked out, but there's no Offsite scan. Check they left with permission."))
    return out


# ------------------------------------------------------------------ cases

def open_case(emp, site_id, source, discovered_at, last_seen_at="", last_seen="", count_id=None, eta_id=None):
    """Open an unaccounted case with its incident report and Log Book entry. Returns the case id.
    The caller commits."""
    db = get_db()
    by, at = actor_name(), fmt(now())
    site = sites.get_site(site_id)
    origin = {"count": f"during count #{count_id}", "eta": "after failing to return by their ETA",
              "manual": "by staff"}[source]
    description = (f"{emp['name']} could not be accounted for ({origin}). Discovered {discovered_at[:16].replace('T', ' ')}."
                   + (f" Last seen {last_seen_at[:16].replace('T', ' ')}." if last_seen_at else "")
                   + (f" {last_seen}" if last_seen else "")
                   + " The unaccounted resident case records the search and notifications.")
    inc = db.execute(
        """INSERT INTO incidents (occurred_at, location, type, severity, description, actions_taken, reported_by,
                                  reported_at, location_id)
           VALUES (?, ?, 'Absconding / unaccounted for', 'HIGH', ?, '', ?, ?, ?)""",
        (discovered_at, site["name"] if site else "Facility", description, by, at, site_id)).lastrowid
    db.execute("INSERT INTO incident_people (incident_id, employee_id) VALUES (?, ?)", (inc, emp["id"]))
    case_id = db.execute(
        """INSERT INTO unaccounted (employee_id, location_id, source, count_id, eta_id, incident_id, last_seen_at,
                                    last_seen, discovered_at, opened_by, opened_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (emp["id"], site_id, source, count_id, eta_id, inc, last_seen_at or None, last_seen, discovered_at,
         by, at)).lastrowid
    db.execute("""INSERT INTO logbook (ts, kind, category, employee_id, details, created_by, created_at,
                                     incident_id, location_id)
                  VALUES (?, 'onsite', 'Incident', ?, ?, ?, ?, ?, ?)""",
               (discovered_at, emp["id"],
                f"Resident unaccounted for: {emp['name']} ({origin}). Unaccounted case #{case_id}, "
                f"incident report #{inc}.", by, at, inc, site_id))
    audit("case_opened", "unaccounted", case_id, {"resident": emp["name"], "source": source, "incident": inc},
          site_id=site_id)
    return case_id


def _addendum(case, text):
    if case["incident_id"]:
        get_db().execute("INSERT INTO incident_addenda (incident_id, text, by_name, at) VALUES (?, ?, ?, ?)",
                         (case["incident_id"], f"[Unaccounted case #{case['id']}] {text}", actor_name(), fmt(now())))


def _when(date, time, default=None):
    """'YYYY-MM-DD' + 'HH:MM' -> timestamp, or None if invalid. Blank time -> default."""
    if not time and default:
        return default
    try:
        return fmt(datetime.strptime(f"{date}T{time}", "%Y-%m-%dT%H:%M")) if _HHMM.match(time or "") else None
    except ValueError:
        return None


# ------------------------------------------------------------------ routes

def register(app, staff_required, current_staff):

    @app.context_processor
    def _acct_ctx():
        ctx = {"mark_labels": MARKS, "system_labels": SYSTEM, "case_statuses": CASE_STATUSES}
        # The alert bar for signed-in staff and the admin (not on the kiosk or sign-in pages).
        if (session.get("admin") or current_staff()) and request.endpoint not in (
                None, "kiosk", "site_kiosk", "admin_login", "staff_login", "static"):
            ctx["acct_alerts"] = alerts(sites.current_site_id())
        return ctx

    def scoped_site(site_id):
        """A site the current user may count: theirs, or (admin) any active one."""
        sid = sites.current_site_id() or site_id
        site = sites.get_site(sid)
        if site is None:
            abort(404)
        sites.require(site["id"])
        return site

    @app.get("/accountability")
    @staff_required
    def accountability():
        sid = sites.current_site_id()
        site_list = [sites.get_site(sid)] if sid else sites.all_sites(active_only=True)
        today = now().date()
        boards = [{"site": s, "today": schedule(s, today), "residents": _counted_residents(s["id"]),
                   "times": site_times(s)} for s in site_list]
        where, args = sites.scope("c.location_id")
        recent = get_db().execute(f"SELECT c.* FROM counts c WHERE 1=1{where} ORDER BY c.completed_at DESC LIMIT 30",
                                  args).fetchall()
        where, args = sites.scope("u.location_id")
        closed = get_db().execute(
            f"""SELECT u.*, e.name FROM unaccounted u JOIN employees e ON e.id = u.employee_id
                WHERE u.status = 'CLOSED'{where} ORDER BY u.closed_at DESC LIMIT 20""", args).fetchall()
        return render_template("accountability/index.html", boards=boards, recent=recent,
                               cases=open_cases(sid), closed=closed, now_dt=now(),
                               hd_summary=homedetention.summary(homedetention.residents()),
                               hd_hours=current_app.config["HD_CONTACT_HOURS"])

    @app.get("/accountability/count")
    @staff_required
    def count_sheet():
        site = scoped_site(request.args.get("site", type=int))
        return render_count(site, {}, {}, fmt(now()), "")

    def render_count(site, marks, notes, started_at, general):
        current = now()
        slot = match_slot(site, parse(started_at))
        return render_template("accountability/count.html", site=site, roster=roster(site["id"]), marks=marks,
                               notes=notes, started_at=started_at, general=general, slot=slot,
                               now_ts=fmt(current),
                               earliest=fmt(current - timedelta(hours=COUNT_TIME_BACK_HOURS)))

    @app.post("/accountability/count")
    @staff_required
    def count_save():
        site = scoped_site(request.form.get("site_id", type=int))
        current = now()
        # Count time: when the count was walked. Staff can change it (a count written up after it was
        # done), up to COUNT_TIME_BACK_HOURS back and never in the future. It decides which scheduled
        # count this one covers.
        raw = request.form.get("started_at", "").strip()
        started, time_error = current, None
        if raw:
            try:
                started = datetime.strptime(raw[:16], "%Y-%m-%dT%H:%M")
            except ValueError:
                time_error = "Enter the count time as a date and 24-hour time."
            else:
                if started > current + timedelta(minutes=1):
                    time_error = "The count time can't be in the future."
                elif started < current - timedelta(hours=COUNT_TIME_BACK_HOURS):
                    time_error = (f"The count time can't be more than {COUNT_TIME_BACK_HOURS} hours ago. "
                                  "Note an older count in the Log Book instead.")
                started = min(started, current)
        rows = roster(site["id"])
        marks = {r["id"]: request.form.get(f"s_{r['id']}", "") for r in rows}
        notes = {r["id"]: request.form.get(f"n_{r['id']}", "").strip()[:300] for r in rows}
        general = request.form.get("notes", "").strip()[:2000]
        missing = [r["name"] for r in rows if marks[r["id"]] not in MARKS]
        if not rows:
            flash("There are no active In House Residents at this site to count.", "error")
            return redirect(url_for("accountability"))
        if time_error:
            flash(time_error, "error")
            return render_count(site, marks, notes, fmt(current), general)
        if missing:
            flash("Mark every resident before saving. Not marked: " + ", ".join(missing) + ".", "error")
            return render_count(site, marks, notes, fmt(started), general)

        db = get_db()
        slot = match_slot(site, started)
        tally = {k: sum(1 for v in marks.values() if v == k) for k in MARKS}
        count_id = db.execute(
            """INSERT INTO counts (location_id, kind, scheduled_for, started_at, completed_at, by_name, total, present,
                                   out_ok, unaccounted, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (site["id"], "scheduled" if slot else "unscheduled", slot, fmt(started), fmt(current), actor_name(),
             len(rows), tally["PRESENT"], tally["OUT"], tally["UNACCOUNTED"], general)).lastrowid
        for r in rows:
            db.execute("INSERT INTO count_entries (count_id, employee_id, status, system_status, note) "
                       "VALUES (?, ?, ?, ?, ?)", (count_id, r["id"], marks[r["id"]], r["system"], notes[r["id"]]))
        audit("count_completed", "counts", count_id,
              {"scheduled_for": slot, "count_time": fmt(started), "total": len(rows),
               **{k.lower(): v for k, v in tally.items()}},
              site_id=site["id"])
        opened = []
        for r in rows:
            if marks[r["id"]] != "UNACCOUNTED":
                continue
            if r["case_id"]:
                _addendum(db.execute("SELECT * FROM unaccounted WHERE id = ?", (r["case_id"],)).fetchone(),
                          f"Still unaccounted at count #{count_id}.")
                continue
            last_seen_at = r["ts"] or ""
            last_seen = (f"Last scan: {'Onsite' if r['direction'] == 'IN' else 'Offsite'}"
                         + (f" to {r['destination']}" if r["destination"] else "") + "."
                         if r["direction"] else "")
            if notes[r["id"]]:
                last_seen += f" Count note: {notes[r['id']]}"
            emp = db.execute("SELECT * FROM employees WHERE id = ?", (r["id"],)).fetchone()
            opened.append(open_case(emp, site["id"], "count", fmt(current), last_seen_at, last_seen.strip(),
                                    count_id=count_id))
        db.commit()
        if tally["UNACCOUNTED"]:
            flash(f"Count saved. {tally['UNACCOUNTED']} unaccounted: start the search and record each step "
                  "in the case.", "error")
        else:
            flash(f"Count saved: all {len(rows)} residents accounted for.", "ok")
        return redirect(url_for("count_view", count_id=count_id))

    @app.get("/accountability/counts/<int:count_id>")
    @staff_required
    def count_view(count_id):
        c = get_db().execute("SELECT * FROM counts WHERE id = ?", (count_id,)).fetchone()
        if c is None:
            abort(404)
        sites.require(c["location_id"])
        entries = get_db().execute(
            """SELECT ce.*, e.name, e.category,
                      (SELECT id FROM unaccounted u WHERE u.employee_id = ce.employee_id
                         AND (u.count_id = ce.count_id OR u.status != 'CLOSED') ORDER BY u.id DESC LIMIT 1) AS case_id
               FROM count_entries ce JOIN employees e ON e.id = ce.employee_id
               WHERE ce.count_id = ? ORDER BY CASE ce.status WHEN 'UNACCOUNTED' THEN 0 WHEN 'OUT' THEN 1 ELSE 2 END,
                     e.name COLLATE NOCASE""", (count_id,)).fetchall()
        return render_template("accountability/count_view.html", c=c, entries=entries, site=sites.get_site(c["location_id"]),
                               issues=mismatches(entries))

    # ---------------------------------------------------------------- cases

    def residents():
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"SELECT id, name, category, location_id FROM employees WHERE active = 1 AND category IN ({marks}){where} "
            "ORDER BY name COLLATE NOCASE", (*RESIDENT_CATEGORIES, *args)).fetchall()

    def get_case(case_id):
        case = get_db().execute(
            """SELECT u.*, e.name, e.category FROM unaccounted u JOIN employees e ON e.id = u.employee_id
               WHERE u.id = ?""", (case_id,)).fetchone()
        if case is None:
            abort(404)
        sites.require(case["location_id"])
        return case

    @app.route("/accountability/cases/new", methods=["GET", "POST"])
    @staff_required
    def case_new():
        f = request.values
        v = {"employee_id": f.get("resident", type=int) or f.get("employee_id", type=int),
             "eta_id": f.get("eta", type=int) or f.get("eta_id", type=int),
             "date": f.get("date", now().strftime("%Y-%m-%d")), "time": f.get("time", now().strftime("%H:%M")),
             "seen_date": f.get("seen_date", ""), "seen_time": f.get("seen_time", ""),
             "last_seen": f.get("last_seen", "").strip()[:500]}
        entry = None
        if v["eta_id"]:
            entry = get_db().execute(
                """SELECT l.*, e.location_id, m.destination FROM eta_log l JOIN employees e ON e.id = l.employee_id
                   LEFT JOIN movement_plans m ON m.id = l.plan_id WHERE l.id = ?""", (v["eta_id"],)).fetchone()
            if entry is None or not sites.in_scope(entry["location_id"]):
                entry, v["eta_id"] = None, None
        if request.method == "GET":
            if entry:
                v["employee_id"] = entry["employee_id"]
                v["seen_date"], v["seen_time"] = entry["left_at"][:10], entry["left_at"][11:16]
                v["last_seen"] = v["last_seen"] or (
                    f"Scanned Offsite{(' to ' + entry['destination']) if entry['destination'] else ''}; "
                    f"due back {entry['eta'][11:16] if entry['eta'] else '(no ETA)'}.")
            return render_template("accountability/case_new.html", v=v, residents=residents())
        errors = []
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (v["employee_id"],)).fetchone() \
            if v["employee_id"] else None
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES or not sites.in_scope(emp["location_id"]):
            errors.append("Pick the resident.")
        discovered = _when(v["date"], v["time"])
        if not discovered:
            errors.append("Enter when they were found to be unaccounted for (date and 24-hour HH:MM).")
        elif discovered > fmt(now() + timedelta(minutes=5)):
            errors.append("That time is in the future.")
        last_seen_at = None
        if v["seen_time"]:
            last_seen_at = _when(v["seen_date"] or v["date"], v["seen_time"])
            if not last_seen_at:
                errors.append("Last seen time must be 24-hour HH:MM.")
            elif discovered and last_seen_at > discovered:
                errors.append("Last seen must be before they were found missing.")
        if emp and not errors:
            existing = get_db().execute("SELECT id FROM unaccounted WHERE employee_id = ? AND status != 'CLOSED'",
                                        (emp["id"],)).fetchone()
            if existing:
                flash(f"{emp['name']} already has an open case.", "error")
                return redirect(url_for("case_view", case_id=existing["id"]))
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("accountability/case_new.html", v=v, residents=residents())
        case_id = open_case(emp, emp["location_id"], "eta" if entry else "manual", discovered,
                            last_seen_at or "", v["last_seen"], eta_id=v["eta_id"])
        get_db().commit()
        flash("Case opened and incident report filed. Record each search and notification step below.", "ok")
        return redirect(url_for("case_view", case_id=case_id))

    @app.get("/accountability/cases/<int:case_id>")
    @staff_required
    def case_view(case_id):
        case = get_case(case_id)
        steps = get_db().execute("SELECT * FROM unaccounted_steps WHERE case_id = ? ORDER BY done_at, id",
                                 (case_id,)).fetchall()
        done = {}
        for s in steps:
            done.setdefault(s["step"], s)
        elapsed = int(((parse(case["closed_at"]) if case["closed_at"] else now())
                       - parse(case["discovered_at"])).total_seconds() // 60)
        return render_template("accountability/case.html", case=case, steps=steps, done=done, step_list=STEPS,
                               step_labels=STEP_LABELS, outcomes=OUTCOMES, elapsed=elapsed,
                               today=now().strftime("%Y-%m-%d"), now_hm=now().strftime("%H:%M"),
                               site=sites.get_site(case["location_id"]),
                               person=get_db().execute("SELECT * FROM employees WHERE id = ?",
                                                       (case["employee_id"],)).fetchone())

    @app.post("/accountability/cases/<int:case_id>/step")
    @staff_required
    def case_step(case_id):
        case = get_case(case_id)
        step = request.form.get("step", "")
        note = request.form.get("note", "").strip()[:1000]
        done_at = _when(request.form.get("date", ""), request.form.get("time", "").strip())
        if case["status"] == "CLOSED":
            flash("This case is closed. Add new information to the incident report instead.", "error")
        elif step not in STEP_LABELS:
            flash("Pick a step.", "error")
        elif not done_at:
            flash("Enter when it was done (24-hour HH:MM).", "error")
        elif done_at > fmt(now() + timedelta(minutes=5)):
            flash("That time is in the future.", "error")
        elif not note:
            flash("Add a note: what you found, or who you spoke to.", "error")
        else:
            get_db().execute("INSERT INTO unaccounted_steps (case_id, step, done_at, note, by_name, at) "
                             "VALUES (?, ?, ?, ?, ?, ?)", (case_id, step, done_at, note, actor_name(), fmt(now())))
            _addendum(case, f"{STEP_LABELS[step]} at {done_at[11:16]} ({done_at[:10]}). {note}")
            get_db().commit()
            audit("case_step", "unaccounted", case_id, {"step": step, "done_at": done_at},
                  site_id=case["location_id"])
            flash(f"Recorded: {STEP_LABELS[step]}.", "ok")
        return redirect(url_for("case_view", case_id=case_id))

    @app.post("/accountability/cases/<int:case_id>/status")
    @staff_required
    def case_status(case_id):
        case = get_case(case_id)
        action = request.form.get("action", "")
        notes = request.form.get("notes", "").strip()[:2000]
        by, at = actor_name(), fmt(now())
        db = get_db()
        if case["status"] == "CLOSED":
            flash("This case is already closed.", "error")
        elif action == "escape":
            if case["status"] == "ESCAPE":
                flash("An escape has already been reported for this case.", "error")
            elif not notes:
                flash("Say who the escape was reported to and how.", "error")
            else:
                db.execute("UPDATE unaccounted SET status = 'ESCAPE', escape_declared_at = ?, escape_declared_by = ? "
                           "WHERE id = ?", (at, by, case_id))
                _addendum(case, f"Escape reported. {notes}")
                db.commit()
                audit("case_escape", "unaccounted", case_id, {"notes": notes}, site_id=case["location_id"])
                flash("Escape reported and recorded on the incident report.", "ok")
        elif action == "close":
            outcome = request.form.get("outcome", "")
            if outcome not in OUTCOMES:
                flash("Pick the outcome.", "error")
            elif not notes:
                flash("Add notes: where they were found, when, and by whom.", "error")
            else:
                db.execute("UPDATE unaccounted SET status = 'CLOSED', outcome = ?, outcome_notes = ?, closed_at = ?, "
                           "closed_by = ? WHERE id = ?", (outcome, notes, at, by, case_id))
                _addendum(case, f"Case closed: {outcome}. {notes}")
                db.commit()
                audit("case_closed", "unaccounted", case_id, {"outcome": outcome, "before": case["status"]},
                      site_id=case["location_id"])
                flash("Case closed. Review the incident report and close it when the follow-up is done.", "ok")
        else:
            abort(400)
        return redirect(url_for("case_view", case_id=case_id))
