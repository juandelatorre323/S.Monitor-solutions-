"""Bed and room management (Accountability): who sleeps where, isolation and quarantine, and rosters.

The board shows each room's beds. Staff drag a resident onto a bed (or tap the resident, then the bed).
Every move is kept in bed_assignments, so it's always possible to see who was in a bed on a given day.
A resident who is archived, transferred or no longer In House loses their bed by themselves.

Isolation / quarantine is set on a resident, and a room can be set aside for it. Placements that mix
flagged and unflagged residents (or men and women) ask for confirmation, and the audit log records the
warning that was overridden. The reason is health information: it shows on the board to signed-in
staff and viewing it is recorded, but it is never printed on a roster.

Printable rosters, always drawn from the latest data: a fire drill roster of everyone in the building
(residents, staff, visitors), a headcount sheet, and a 24-hour sheet with a column per scheduled count.
"""
import re
import sqlite3
from datetime import timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

from . import accountability, clock, sites
from .db import CATEGORY_LABELS, fmt, get_db, now
from .security import actor_name, audit, audit_seen

HOUSED = "in_house_resident"
FLAGS = {"ISOLATION": "Isolation", "QUARANTINE": "Quarantine"}
ROSTERS = {"fire": "Fire Drill Roster", "count": "Headcount Sheet", "day": "24-Hour Headcount Sheet"}
SETUP_CATEGORIES = ("administrative", "case_manager")     # may change rooms and beds, with the admin
MAX_BEDS = 40
SYSTEM = ("system", None, "System")

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    location_id INTEGER NOT NULL REFERENCES locations(id),
    name        TEXT NOT NULL,
    isolation   INTEGER NOT NULL DEFAULT 0,  -- set aside for isolation / quarantine
    active      INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS beds (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id        INTEGER NOT NULL REFERENCES rooms(id),
    label          TEXT NOT NULL,
    out_of_service TEXT NOT NULL DEFAULT '', -- why, or '' when it can be used
    active         INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS bed_assignments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bed_id      INTEGER NOT NULL REFERENCES beds(id),
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    room_name   TEXT NOT NULL,               -- as they were called at the time
    bed_label   TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    started_by  TEXT NOT NULL,
    ended_at    TEXT,
    ended_by    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_bed_taken ON bed_assignments(bed_id) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_bed_person ON bed_assignments(employee_id) WHERE ended_at IS NULL;
CREATE TABLE IF NOT EXISTS isolation_flags (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    kind        TEXT NOT NULL,               -- ISOLATION / QUARANTINE
    reason      TEXT NOT NULL,
    review_on   TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL,
    started_by  TEXT NOT NULL,
    ended_at    TEXT,
    ended_by    TEXT,
    end_note    TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_isolation_person ON isolation_flags(employee_id) WHERE ended_at IS NULL;
"""


def migrate(db):
    db.executescript(SCHEMA)


def natural(text):
    """Sort key: Room 2 before Room 10."""
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", text or "")]


def sync():
    """End the bed assignments (and flags) of people who have left, so nobody has to remember to."""
    db, at, done = get_db(), fmt(now()), []
    for a in db.execute("""SELECT a.*, e.name FROM bed_assignments a JOIN employees e ON e.id = a.employee_id
                           WHERE a.ended_at IS NULL AND (e.active = 0 OR e.category != ?
                                                         OR e.location_id != a.location_id)""", (HOUSED,)).fetchall():
        if db.execute("UPDATE bed_assignments SET ended_at = ?, ended_by = 'System' WHERE id = ? AND ended_at IS NULL",
                      (at, a["id"])).rowcount:
            done.append(("bed_released", a, {"resident": a["name"], "room": a["room_name"], "bed": a["bed_label"],
                                             "reason": "No longer an In House Resident here"}, a["location_id"]))
    for f in db.execute("""SELECT f.*, e.name, e.location_id FROM isolation_flags f JOIN employees e ON e.id = f.employee_id
                           WHERE f.ended_at IS NULL AND (e.active = 0 OR e.category != ?)""", (HOUSED,)).fetchall():
        if db.execute("UPDATE isolation_flags SET ended_at = ?, ended_by = 'System', "
                      "end_note = 'No longer an In House Resident' WHERE id = ? AND ended_at IS NULL",
                      (at, f["id"])).rowcount:
            done.append(("isolation_ended", f, {"resident": f["name"], "kind": f["kind"],
                                                "reason": "No longer an In House Resident"}, f["location_id"]))
    if done:
        db.commit()
    for action, row, details, site_id in done:
        audit(action, "employees", row["employee_id"], details, site_id=site_id, who=SYSTEM)


def housing(site_id):
    """{resident id: {"room", "bed", "flag"}} for a site's In House Residents (after sync())."""
    return {r["id"]: {"room": r["room"] or "", "bed": r["bed"] or "", "flag": r["flag"] or ""}
            for r in get_db().execute(
                """SELECT e.id, r.name AS room, b.label AS bed, f.kind AS flag FROM employees e
                   LEFT JOIN bed_assignments a ON a.employee_id = e.id AND a.ended_at IS NULL
                   LEFT JOIN beds b ON b.id = a.bed_id
                   LEFT JOIN rooms r ON r.id = b.room_id
                   LEFT JOIN isolation_flags f ON f.employee_id = e.id AND f.ended_at IS NULL
                   WHERE e.location_id = ? AND e.category = ?""", (site_id, HOUSED))}


def active_flag(emp_id):
    return get_db().execute("SELECT * FROM isolation_flags WHERE employee_id = ? AND ended_at IS NULL",
                            (emp_id,)).fetchone()


def register(app, staff_required, current_staff):

    def can_set_up():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in SETUP_CATEGORIES)

    @app.context_processor
    def _bed_ctx():
        return {"isolation_labels": FLAGS}

    def the_site():
        """One site at a time: the current one, or the one picked (admin viewing every site)."""
        sid = sites.current_site_id() or request.values.get("site", type=int)
        if not sid:
            sid = next((s["id"] for s in sites.all_sites(active_only=True)), None) or sites.default_site_id()
        site = sites.get_site(sid)
        if site is None:
            abort(404)
        sites.require(site["id"])
        return site

    def people(site_id):
        rows = get_db().execute(
            """SELECT e.id, e.name, e.sex, e.reg_no, f.id AS flag_id, f.kind AS flag, f.reason, f.review_on, f.started_at,
                      f.started_by, a.bed_id, p.direction
               FROM employees e
               LEFT JOIN isolation_flags f ON f.employee_id = e.id AND f.ended_at IS NULL
               LEFT JOIN bed_assignments a ON a.employee_id = e.id AND a.ended_at IS NULL
               LEFT JOIN punches p ON p.id = (SELECT id FROM punches WHERE employee_id = e.id AND voided_at IS NULL
                                              ORDER BY ts DESC, id DESC LIMIT 1)
               WHERE e.active = 1 AND e.category = ? AND e.location_id = ? ORDER BY e.name COLLATE NOCASE""",
            (HOUSED, site_id)).fetchall()
        return [dict(r) for r in rows]

    def rooms_of(site_id, residents):
        by_bed = {p["bed_id"]: p for p in residents if p["bed_id"]}
        db = get_db()
        rooms = [dict(r, beds=[]) for r in db.execute("SELECT * FROM rooms WHERE location_id = ? AND active = 1",
                                                      (site_id,))]
        for room in rooms:
            room["beds"] = sorted((dict(b, person=by_bed.get(b["id"])) for b in db.execute(
                "SELECT * FROM beds WHERE room_id = ? AND active = 1", (room["id"],))), key=lambda b: natural(b["label"]))
            here = [b["person"] for b in room["beds"] if b["person"]]
            flagged = {p["flag"] for p in here}
            room["conflict"] = len(flagged) > 1 or (bool(room["isolation"]) and None in flagged)
        return sorted(rooms, key=lambda r: natural(r["name"]))

    def bed_row(bed_id):
        return get_db().execute(
            """SELECT b.*, r.name AS room_name, r.isolation, r.location_id FROM beds b JOIN rooms r ON r.id = b.room_id
               WHERE b.id = ? AND b.active = 1 AND r.active = 1""", (bed_id,)).fetchone()

    def warnings_for(person, bed, leaving=()):
        """What to double-check before `person` goes in `bed`. `leaving`: ids moving out of that room now."""
        out = []
        others = [p for p in people(bed["location_id"]) if p["bed_id"] and p["id"] != person["id"] and p["id"] not in leaving]
        others = [p for p in others if (bed_row(p["bed_id"]) or {"room_id": None})["room_id"] == bed["room_id"]]
        room = bed["room_name"]
        if person["flag"]:
            label = FLAGS[person["flag"]].lower()
            mixed = [p["name"] for p in others if p["flag"] != person["flag"]]
            if mixed:
                out.append(f"{person['name']} is in {label}, and {', '.join(mixed)} in {room} "
                           f"{'is' if len(mixed) == 1 else 'are'} not.")
            elif not bed["isolation"]:
                out.append(f"{person['name']} is in {label}, and {room} isn't set aside for that.")
        else:
            sick = [f"{p['name']} ({FLAGS[p['flag']].lower()})" for p in others if p["flag"]]
            if sick:
                out.append(f"{person['name']} would share {room} with {', '.join(sick)}.")
            elif bed["isolation"]:
                out.append(f"{room} is set aside for isolation or quarantine, and {person['name']} has neither flag.")
        if person["sex"] and any(p["sex"] and p["sex"] != person["sex"] for p in others):
            out.append(f"{room} would have both men and women.")
        return out

    # ---------------------------------------------------------------- the board

    @app.get("/accountability/beds")
    @staff_required
    def beds():
        sync()
        site = the_site()
        residents = people(site["id"])
        rooms = rooms_of(site["id"], residents)
        flagged = [p for p in residents if p["flag"]]
        if flagged:
            audit_seen("isolation_viewed", "rooms", "", {"record": "Bed board"}, site_id=site["id"])
        all_beds = [b for r in rooms for b in r["beds"]]
        history = get_db().execute(
            """SELECT a.*, e.name FROM bed_assignments a JOIN employees e ON e.id = a.employee_id
               WHERE a.location_id = ? ORDER BY a.started_at DESC, a.id DESC LIMIT 40""", (site["id"],)).fetchall()
        return render_template(
            "accountability/beds.html", site=site, rooms=rooms, residents=residents, flagged=flagged,
            pool=[p for p in residents if not p["bed_id"]], history=history, can_set_up=can_set_up(),
            today=now().strftime("%Y-%m-%d"),
            tally={"beds": len(all_beds), "taken": sum(1 for b in all_beds if b["person"]),
                   "closed": sum(1 for b in all_beds if b["out_of_service"] and not b["person"])})

    @app.post("/accountability/beds/move")
    @staff_required
    def bed_move():
        sync()
        f, db = request.form, get_db()
        emp = db.execute("SELECT * FROM employees WHERE id = ?", (f.get("employee_id", type=int),)).fetchone()
        if emp is None or emp["category"] != HOUSED or not emp["active"]:
            return jsonify({"error": "That resident isn't an active In House Resident any more."}), 400
        sites.require(emp["location_id"])
        everyone = {p["id"]: p for p in people(emp["location_id"])}
        person = everyone[emp["id"]]
        old = bed_row(person["bed_id"]) if person["bed_id"] else None
        bed = None
        if f.get("bed_id"):
            bed = bed_row(f.get("bed_id", type=int))
            if bed is None or bed["location_id"] != emp["location_id"]:
                return jsonify({"error": "That bed doesn't exist any more."}), 400
            if bed["out_of_service"]:
                return jsonify({"error": f"That bed is out of service: {bed['out_of_service']}."}), 400
        if (bed["id"] if bed else None) == person["bed_id"]:
            return jsonify({"ok": True})
        other = next((p for p in everyone.values() if bed and p["bed_id"] == bed["id"]), None)
        # The person the browser showed in that bed must still be the one there.
        if bed and f.get("expect", "") != (str(other["id"]) if other else ""):
            return jsonify({"error": "Someone else just changed that bed. The board has been updated."}), 400

        notes = []
        if other:
            notes.append(f"{other['name']} is in that bed. " + (
                f"They will move to {old['room_name']}, bed {old['label']}." if old and not old["out_of_service"]
                else "They will have no bed."))
        swap_to = old if other and old and not old["out_of_service"] else None
        if bed:
            notes += warnings_for(person, bed, leaving=(other["id"],) if other else ())
        if swap_to:
            notes += warnings_for(other, swap_to, leaving=(person["id"],))
        if notes and f.get("confirm") != "1":
            return jsonify({"confirm": notes}), 409

        by, at = actor_name(), fmt(now())

        def put(who, where):
            db.execute("""INSERT INTO bed_assignments (bed_id, employee_id, location_id, room_name, bed_label, started_at,
                                                       started_by) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (where["id"], who["id"], emp["location_id"], where["room_name"], where["label"], at, by))
        for p in (person, other):
            if p:
                db.execute("UPDATE bed_assignments SET ended_at = ?, ended_by = ? WHERE employee_id = ? AND ended_at IS NULL",
                           (at, by, p["id"]))
        try:
            if bed:
                put(person, bed)
            if swap_to:
                put(other, swap_to)
        except sqlite3.IntegrityError:                            # two people moved into it at the same moment
            db.rollback()
            return jsonify({"error": "Someone else just changed that bed. The board has been updated."}), 400
        db.commit()
        for p, was, to in ((person, old, bed), (other, bed, swap_to)):
            if p:
                audit("bed_assigned" if to else "bed_released", "employees", p["id"],
                      {"resident": p["name"], "from": f"{was['room_name']} / {was['label']}" if was else "No bed",
                       "to": f"{to['room_name']} / {to['label']}" if to else "No bed",
                       **({"confirmed": " ".join(notes)} if notes else {})}, site_id=emp["location_id"])
        return jsonify({"ok": True})

    # ---------------------------------------------------------------- isolation and quarantine

    @app.post("/accountability/beds/flags")
    @staff_required
    def isolation_add():
        f, db = request.form, get_db()
        emp = db.execute("SELECT * FROM employees WHERE id = ?", (f.get("employee_id", type=int),)).fetchone()
        if emp is None or emp["category"] != HOUSED or not emp["active"]:
            abort(404)
        sites.require(emp["location_id"])
        kind, reason, review = f.get("kind"), f.get("reason", "").strip()[:500], f.get("review_on", "").strip()
        if kind not in FLAGS or not reason:
            flash("Pick Isolation or Quarantine and give the reason.", "error")
        elif review and not re.fullmatch(r"\d{4}-\d\d-\d\d", review):
            flash("The review date isn't valid.", "error")
        elif active_flag(emp["id"]):
            flash(f"{emp['name']} is already flagged. End that first.", "error")
        else:
            db.execute("""INSERT INTO isolation_flags (employee_id, kind, reason, review_on, started_at, started_by)
                          VALUES (?, ?, ?, ?, ?, ?)""", (emp["id"], kind, reason, review, fmt(now()), actor_name()))
            db.commit()
            audit("isolation_started", "employees", emp["id"],
                  {"resident": emp["name"], "kind": kind, "review_on": review}, site_id=emp["location_id"])
            flash(f"{emp['name']} is now in {FLAGS[kind].lower()}. Move them to a suitable bed if needed.", "ok")
        return redirect(url_for("beds", site=emp["location_id"]))

    @app.post("/accountability/beds/flags/<int:flag_id>/end")
    @staff_required
    def isolation_end(flag_id):
        db = get_db()
        row = db.execute("""SELECT f.*, e.name, e.location_id FROM isolation_flags f JOIN employees e ON e.id = f.employee_id
                            WHERE f.id = ?""", (flag_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        note = request.form.get("note", "").strip()[:500]
        if not note:
            flash("Say why it's ending, for example who cleared them.", "error")
        elif db.execute("UPDATE isolation_flags SET ended_at = ?, ended_by = ?, end_note = ? WHERE id = ? AND ended_at IS NULL",
                        (fmt(now()), actor_name(), note, flag_id)).rowcount:
            db.commit()
            audit("isolation_ended", "employees", row["employee_id"], {"resident": row["name"], "kind": row["kind"]},
                  site_id=row["location_id"])
            flash(f"{FLAGS[row['kind']]} ended for {row['name']}.", "ok")
        return redirect(url_for("beds", site=row["location_id"]))

    # ---------------------------------------------------------------- rooms and beds

    @app.route("/accountability/beds/rooms", methods=["GET", "POST"])
    @staff_required
    def bed_rooms():
        if not can_set_up():
            abort(403)
        sync()
        site, db = the_site(), get_db()
        if request.method == "POST":
            problem = change_rooms(site, db, request.form)
            if problem:
                flash(problem, "error")
            return redirect(url_for("bed_rooms", site=site["id"]))
        return render_template("accountability/bed_rooms.html", site=site, rooms=rooms_of(site["id"], people(site["id"])),
                               max_beds=MAX_BEDS)

    def change_rooms(site, db, f):
        """Make one change from the rooms page. Returns a message if it can't be done."""
        action, name = f.get("action", ""), f.get("name", "").strip()[:60]
        isolation = 1 if f.get("isolation") else 0

        def taken(name, but=None):
            return any(r["name"].lower() == name.lower() and r["id"] != but for r in db.execute(
                "SELECT id, name FROM rooms WHERE location_id = ? AND active = 1", (site["id"],)))
        if action == "add_room":
            count = f.get("beds", type=int) or 0
            if not name or not 1 <= count <= MAX_BEDS:
                return f"Enter a room name and 1 to {MAX_BEDS} beds."
            if taken(name):
                return f"There's already a room called {name}."
            room_id = db.execute("INSERT INTO rooms (location_id, name, isolation) VALUES (?, ?, ?)",
                                 (site["id"], name, isolation)).lastrowid
            for i in range(count):
                db.execute("INSERT INTO beds (room_id, label) VALUES (?, ?)", (room_id, str(i + 1)))
            db.commit()
            audit("room_changed", "rooms", room_id, {"name": name, "change": f"Added with {count} beds",
                                                     "isolation": bool(isolation)}, site_id=site["id"])
            return None
        room = db.execute("SELECT * FROM rooms WHERE id = ? AND location_id = ? AND active = 1",
                          (f.get("room_id", type=int), site["id"])).fetchone()
        if room is None:
            abort(404)
        inside = "SELECT COUNT(*) FROM bed_assignments a JOIN beds b ON b.id = a.bed_id WHERE a.ended_at IS NULL AND "
        change = ""
        if action == "edit_room":
            if not name or taken(name, room["id"]):
                return "Give the room a name that isn't already used."
            db.execute("UPDATE rooms SET name = ?, isolation = ? WHERE id = ?", (name, isolation, room["id"]))
            change = f"Renamed from {room['name']}" if name != room["name"] else ""
            change += ("; " if change else "") + f"Isolation room: {'yes' if isolation else 'no'}"
        elif action == "remove_room":
            if db.execute(inside + "b.room_id = ?", (room["id"],)).fetchone()[0]:
                return f"Move everyone out of {room['name']} before removing it."
            db.execute("UPDATE rooms SET active = 0 WHERE id = ?", (room["id"],))
            change = "Removed"
        elif action == "add_bed":
            labels = [b["label"] for b in db.execute("SELECT label FROM beds WHERE room_id = ? AND active = 1", (room["id"],))]
            if len(labels) >= MAX_BEDS:
                return f"A room can have up to {MAX_BEDS} beds."
            label = next(str(i) for i in range(1, MAX_BEDS * 2) if str(i) not in labels)
            db.execute("INSERT INTO beds (room_id, label) VALUES (?, ?)", (room["id"], label))
            change = f"Bed {label} added"
        elif action in ("edit_bed", "remove_bed"):
            bed = db.execute("SELECT * FROM beds WHERE id = ? AND room_id = ? AND active = 1",
                             (f.get("bed_id", type=int), room["id"])).fetchone()
            if bed is None:
                abort(404)
            used = db.execute(inside + "b.id = ?", (bed["id"],)).fetchone()[0]
            reason, label = f.get("out_of_service", "").strip()[:120], f.get("label", "").strip()[:20]
            if used and (action == "remove_bed" or reason):
                return f"Move the resident out of bed {bed['label']} first."
            if action == "remove_bed":
                db.execute("UPDATE beds SET active = 0 WHERE id = ?", (bed["id"],))
                change = f"Bed {bed['label']} removed"
            else:
                if not label or db.execute("SELECT 1 FROM beds WHERE room_id = ? AND active = 1 AND id != ? "
                                           "AND label = ? COLLATE NOCASE", (room["id"], bed["id"], label)).fetchone():
                    return "Give the bed a label that isn't already used in the room."
                db.execute("UPDATE beds SET label = ?, out_of_service = ? WHERE id = ?", (label, reason, bed["id"]))
                change = f"Bed {bed['label']}: now {label}, " + (f"out of service ({reason})" if reason else "in service")
        else:
            abort(400)
        db.commit()
        audit("room_changed", "rooms", room["id"], {"name": name or room["name"], "change": change}, site_id=site["id"])
        flash("Saved.", "ok")
        return None

    # ---------------------------------------------------------------- printable rosters

    @app.get("/accountability/roster/<kind>")
    @staff_required
    def print_roster(kind):
        if kind not in ROSTERS:
            abort(404)
        from . import visitors
        site = the_site()
        regs = {p["id"]: p["reg_no"] for p in people(site["id"])}
        rows = [dict(r, reg_no=regs.get(r["id"]) or "") for r in accountability.roster(site["id"])]
        ids = {r["id"] for r in rows}
        here = [r for r in rows if r["system"] != "offsite" and r["system"] != "other_site"]
        # Anyone else scanned in here: staff, Home Detention Residents, residents of another site.
        others = [dict(r) for r in clock.currently_in(site["id"]) if r["id"] not in ids]
        audit("roster_printed", "rosters", kind, {"type": ROSTERS[kind], "residents": len(rows)}, site_id=site["id"])
        times = accountability.site_times(site) if kind == "day" else []
        return render_template(
            "accountability/roster_print.html", kind=kind, title=ROSTERS[kind], site=site, rows=rows, here=here,
            away=[r for r in rows if r not in here], others=sorted(others, key=lambda r: (r["category"], r["name"].lower())),
            visitors=visitors.here_now(site["id"]) if kind == "fire" else [], times=times or [""] * 6,
            printed_at=fmt(now()), printed_by=actor_name(), auto=request.args.get("print") == "1",
            labels=CATEGORY_LABELS)
