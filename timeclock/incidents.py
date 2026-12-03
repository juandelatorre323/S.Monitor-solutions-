"""Incident reports, filed from the Log Book.

Any staff member (or the admin) can file a report. Filing also writes an "Incident" entry in
the Log Book that links to the report. The original report can't be edited: anyone can add
a time-stamped addendum, and reviewers (the admin, Administrative staff and Case Managers)
set the status with review notes.
"""
import re
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, session, url_for

from . import sites
from .security import actor_name, audit
from .db import CATEGORY_LABELS, RESIDENT_CATEGORIES, fmt, get_db, now

TYPES = ["Altercation / fight", "Contraband", "Substance use", "Medical emergency", "Injury",
         "Threat / verbal abuse", "Property damage", "Rule violation", "Absconding / unaccounted for",
         "Fire / safety hazard", "Other"]
SEVERITIES = {"LOW": "Low", "MEDIUM": "Medium", "HIGH": "High", "CRITICAL": "Critical"}
NOTIFY = ["Case manager", "Administrator on duty", "Probation / parole officer", "Family / emergency contact"]
STATUSES = {"OPEN": "Open", "REVIEW": "Under review", "CLOSED": "Closed"}
REVIEWER_CATEGORIES = ("administrative", "case_manager")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def people_for(ids):
    """{incident_id: [person rows]} for the given incidents."""
    if not ids:
        return {}
    out = {}
    for r in get_db().execute(
            f"""SELECT ip.incident_id, e.id, e.name, e.category FROM incident_people ip
                JOIN employees e ON e.id = ip.employee_id
                WHERE ip.incident_id IN ({','.join('?' * len(ids))}) ORDER BY e.name COLLATE NOCASE""", ids):
        out.setdefault(r["incident_id"], []).append(r)
    return out


def register(app, staff_required, current_staff):

    who = actor_name

    def can_review():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in REVIEWER_CATEGORIES)

    def residents():
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"SELECT id, name, category, location_id FROM employees WHERE category IN ({marks}) AND active = 1"
            f"{where} ORDER BY name COLLATE NOCASE", (*RESIDENT_CATEGORIES, *args)).fetchall()

    @app.context_processor
    def _incident_ctx():
        return {"incident_statuses": STATUSES, "incident_severities": SEVERITIES}

    @app.get("/logbook/incidents")
    @staff_required
    def incident_list():
        status = request.args.get("status", "")
        emp_id = request.args.get("employee", type=int)
        start = request.args.get("start", "")
        end = request.args.get("end", "")
        site_where, args = sites.scope("i.location_id")
        sql = ["SELECT i.* FROM incidents i WHERE 1=1" + site_where]
        if status in STATUSES:
            sql.append("AND i.status = ?")
            args.append(status)
        if emp_id:
            sql.append("AND EXISTS (SELECT 1 FROM incident_people p WHERE p.incident_id = i.id AND p.employee_id = ?)")
            args.append(emp_id)
        if start:
            sql.append("AND i.occurred_at >= ?")
            args.append(start + "T00:00:00")
        if end:
            sql.append("AND i.occurred_at <= ?")
            args.append(end + "T23:59:59")
        sql.append("ORDER BY CASE i.status WHEN 'OPEN' THEN 0 WHEN 'REVIEW' THEN 1 ELSE 2 END, i.occurred_at DESC LIMIT 1000")
        rows = get_db().execute(" ".join(sql), args).fetchall()
        return render_template("incidents/list.html", incidents=rows, people=people_for([r["id"] for r in rows]),
                               residents=residents(), statuses=STATUSES,
                               f={"status": status, "employee": emp_id, "start": start, "end": end})

    @app.route("/logbook/incidents/new", methods=["GET", "POST"])
    @staff_required
    def incident_new():
        f = request.form
        if request.method == "GET":
            return render_template("incidents/new.html", v={}, picked=[], residents=residents(), types=TYPES,
                                   severities=SEVERITIES, notify=NOTIFY, today=now().strftime("%Y-%m-%d"),
                                   now_hm=now().strftime("%H:%M"))
        v = {k: f.get(k, "").strip() for k in ("date", "time", "site_id", "location", "type", "severity", "description",
                                                "actions_taken", "witnesses", "injury_details", "follow_up_details")}
        flags = {k: 1 if f.get(k) else 0 for k in ("injuries", "police", "medical", "follow_up")}
        notified = [n for n in f.getlist("notified") if n in NOTIFY]
        picked = [int(x) for x in f.getlist("people") if x.isdigit()]
        people_rows = residents()
        valid_ids = {r["id"] for r in people_rows}

        errors = []
        try:
            occurred = fmt(datetime.strptime(f"{v['date']}T{v['time']}", "%Y-%m-%dT%H:%M")) \
                if _HHMM.match(v["time"]) else None
        except ValueError:
            occurred = None
        if not occurred:
            errors.append("Enter the date and a 24-hour time (HH:MM) of the incident.")
        elif occurred > fmt(now() + timedelta(minutes=5)):
            errors.append("The incident time can't be in the future.")
        if not v["location"]:
            errors.append("Enter where it happened.")
        if v["type"] not in TYPES:
            errors.append("Pick an incident type.")
        if v["severity"] not in SEVERITIES:
            errors.append("Pick a severity.")
        if not v["description"]:
            errors.append("Describe what happened.")
        if any(p not in valid_ids for p in picked):
            errors.append("Only In House and Home Detention Residents can be listed as involved.")
        if flags["injuries"] and not v["injury_details"]:
            errors.append("Describe the injuries.")
        if flags["follow_up"] and not v["follow_up_details"]:
            errors.append("Say what follow-up is needed.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("incidents/new.html", v=dict(v, **flags, notified=notified), picked=picked,
                                   residents=residents(), types=TYPES, severities=SEVERITIES, notify=NOTIFY,
                                   today=now().strftime("%Y-%m-%d"), now_hm=now().strftime("%H:%M"))

        limits = {"location": 200, "description": 8000, "actions_taken": 4000, "witnesses": 1000,
                  "injury_details": 2000, "follow_up_details": 2000}
        for k, n in limits.items():
            v[k] = v[k][:n]
        by, at = who(), fmt(now())
        first = next((r for r in people_rows if picked and r["id"] == picked[0]), None)
        site_id = sites.site_for_new_record(f.get("site_id", type=int), first)
        db = get_db()
        cur = db.execute(
            """INSERT INTO incidents (occurred_at, location, type, severity, description, actions_taken, witnesses,
                                      injuries, injury_details, police, medical, notified, follow_up,
                                      follow_up_details, reported_by, reported_at, location_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (occurred, v["location"], v["type"], v["severity"], v["description"], v["actions_taken"],
             v["witnesses"], flags["injuries"], v["injury_details"] if flags["injuries"] else "",
             flags["police"], flags["medical"], "|".join(notified), flags["follow_up"],
             v["follow_up_details"] if flags["follow_up"] else "", by, at, site_id))
        inc_id = cur.lastrowid
        for p in sorted(set(picked)):
            db.execute("INSERT INTO incident_people (incident_id, employee_id) VALUES (?, ?)", (inc_id, p))
        # Matching Log Book entry, linked to the report.
        names = [r["name"] for r in residents() if r["id"] in picked]
        summary = f"Incident report #{inc_id}: {v['type']} ({SEVERITIES[v['severity']]}) at {v['location']}."
        if names:
            summary += " Involved: " + ", ".join(names) + "."
        db.execute("""INSERT INTO logbook (ts, kind, category, employee_id, details, created_by, created_at,
                                         incident_id, location_id)
                      VALUES (?, 'onsite', 'Incident', ?, ?, ?, ?, ?, ?)""",
                   (occurred, picked[0] if len(picked) == 1 else None, summary, by, at, inc_id, site_id))
        db.commit()
        audit("incident_filed", "incidents", inc_id, {"type": v["type"], "severity": v["severity"],
                                                      "people": sorted(set(picked))}, site_id=site_id)
        flash(f"Incident report #{inc_id} filed and added to the Log Book.", "ok")
        return redirect(url_for("incident_view", incident_id=inc_id))

    def get_incident(incident_id):
        row = get_db().execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        return row

    @app.get("/logbook/incidents/<int:incident_id>")
    @staff_required
    def incident_view(incident_id):
        inc = get_incident(incident_id)
        addenda = get_db().execute("SELECT * FROM incident_addenda WHERE incident_id = ? ORDER BY at",
                                   (incident_id,)).fetchall()
        return render_template("incidents/view.html", inc=inc, people=people_for([incident_id]).get(incident_id, []),
                               addenda=addenda, notified=[n for n in inc["notified"].split("|") if n],
                               statuses=STATUSES, severities=SEVERITIES, can_review=can_review())

    @app.post("/logbook/incidents/<int:incident_id>/addendum")
    @staff_required
    def incident_addendum(incident_id):
        inc = get_incident(incident_id)
        text = request.form.get("text", "").strip()[:4000]
        if not text:
            flash("Write the addendum first.", "error")
        else:
            get_db().execute("INSERT INTO incident_addenda (incident_id, text, by_name, at) VALUES (?, ?, ?, ?)",
                             (incident_id, text, who(), fmt(now())))
            get_db().commit()
            audit("incident_addendum", "incidents", incident_id, site_id=inc["location_id"])
            flash("Addendum added.", "ok")
        return redirect(url_for("incident_view", incident_id=incident_id))

    @app.post("/logbook/incidents/<int:incident_id>/review")
    @staff_required
    def incident_review(incident_id):
        if not can_review():
            abort(403)
        inc = get_incident(incident_id)
        status = request.form.get("status", "")
        notes = request.form.get("review_notes", "").strip()[:4000]
        if status not in STATUSES:
            flash("Pick a status.", "error")
        elif status == "CLOSED" and not notes and not inc["review_notes"]:
            flash("Add review notes before closing the report.", "error")
        else:
            by, at = who(), fmt(now())
            get_db().execute("UPDATE incidents SET status = ?, review_notes = ?, reviewed_by = ?, reviewed_at = ? "
                             "WHERE id = ?", (status, notes or inc["review_notes"], by, at, incident_id))
            # Keep a trail of every review in the addenda.
            get_db().execute("INSERT INTO incident_addenda (incident_id, text, by_name, at) VALUES (?, ?, ?, ?)",
                             (incident_id, f"[Review] Status: {STATUSES[status]}." + (f" {notes}" if notes else ""),
                              by, at))
            get_db().commit()
            audit("incident_reviewed", "incidents", incident_id, {"status": status, "before": inc["status"]},
                  site_id=inc["location_id"])
            flash(f"Report marked {STATUSES[status]}.", "ok")
        return redirect(url_for("incident_view", incident_id=incident_id))
