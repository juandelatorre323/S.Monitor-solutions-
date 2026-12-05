"""Core time-clock logic: recording scans and computing hours."""
from collections import defaultdict
from datetime import timedelta

from .db import CATEGORY_LABELS, DIRECTION_LABELS, fmt, get_db, normalize_uid, now, parse


def last_punch(employee_id):
    return get_db().execute(
        "SELECT * FROM punches WHERE employee_id = ? AND voided_at IS NULL ORDER BY ts DESC, id DESC LIMIT 1",
        (employee_id,),
    ).fetchone()


def record_scan(raw_uid, debounce_seconds=10, at=None, site_id=None):
    """Handle one tag scan. Toggles the employee between IN and OUT.

    ``site_id`` is the site whose kiosk took the scan (None: the person's own site).

    Returns a dict with a ``status`` of: in, out, duplicate, unknown, inactive, invalid.
    """
    uid = normalize_uid(raw_uid)
    if not uid:
        return {"status": "invalid", "message": "Empty tag read"}

    db = get_db()
    at = at or now()
    ts = fmt(at)

    emp = db.execute("SELECT * FROM employees WHERE tag_uid = ?", (uid,)).fetchone()
    if emp is None:
        db.execute(
            """INSERT INTO unknown_scans (tag_uid, first_seen, last_seen, count, location_id)
               VALUES (?, ?, ?, 1, ?)
               ON CONFLICT(tag_uid) DO UPDATE SET last_seen = excluded.last_seen, count = count + 1,
                                                  location_id = COALESCE(excluded.location_id, location_id)""",
            (uid, ts, ts, site_id),
        )
        db.commit()
        return {"status": "unknown", "uid": uid, "time": ts,
                "message": "Unknown tag. Ask an admin to register it."}

    who = {"uid": uid, "name": emp["name"], "category": emp["category"], "location_id": emp["location_id"],
           "employee_id": emp["id"],
           "category_label": CATEGORY_LABELS.get(emp["category"], emp["category"])}
    if not emp["active"]:
        return {"status": "inactive", **who, "time": ts, "message": "This tag is deactivated."}

    prev = last_punch(emp["id"])
    if prev is not None and debounce_seconds > 0:
        if at - parse(prev["ts"]) < timedelta(seconds=debounce_seconds):
            return {"status": "duplicate", **who,
                    "direction": prev["direction"], "time": prev["ts"],
                    "direction_label": DIRECTION_LABELS[prev["direction"]],
                    "message": "Already recorded. Please wait before scanning again."}

    direction = "OUT" if prev is not None and prev["direction"] == "IN" else "IN"
    cur = db.execute(
        "INSERT INTO punches (employee_id, direction, ts, source, location_id) VALUES (?, ?, ?, 'rfid', ?)",
        (emp["id"], direction, ts, site_id or emp["location_id"]),
    )
    db.commit()

    result = {"status": direction.lower(), **who, "punch_id": cur.lastrowid,
              "direction": direction, "direction_label": DIRECTION_LABELS[direction], "time": ts}
    if direction == "OUT":
        start = parse(prev["ts"])
        result["shift_seconds"] = int((at - start).total_seconds())
    return result


def currently_in(site_id=None):
    """Employees whose most recent punch is IN; with ``site_id``, only those who scanned in there."""
    return get_db().execute(
        f"""SELECT e.id, e.name, e.tag_uid, e.category, e.location_id, p.location_id AS at_site, p.ts AS since
           FROM employees e
           JOIN punches p ON p.id = (
               SELECT id FROM punches WHERE employee_id = e.id AND voided_at IS NULL
               ORDER BY ts DESC, id DESC LIMIT 1)
           WHERE p.direction = 'IN' {"AND p.location_id = ?" if site_id else ""}
           ORDER BY p.ts""", (site_id,) if site_id else ()
    ).fetchall()


# Staff Log "Results" filter: key -> (label, SQL condition on the punches row).
RESULT_FILTERS = {
    "positive": ("Any positive", "(p.ba_result = 'POS' OR p.ua_result = 'POS')"),
    "ba_positive": ("BA positive", "p.ba_result = 'POS'"),
    "ua_positive": ("UA positive", "p.ua_result = 'POS'"),
}


def query_punches(employee_id=None, start=None, end=None, limit=None, category=None, results=None,
                  site_id=None, include_voided=False):
    """Punches filtered by employee, category, date range (start/end are 'YYYY-MM-DD', inclusive),
    optionally BA/UA results (a key of RESULT_FILTERS) and the person's site."""
    sql = ["""SELECT p.*, e.name, e.tag_uid, e.category, e.location_id AS home_site FROM punches p
              JOIN employees e ON e.id = p.employee_id WHERE 1=1"""]
    args = []
    if not include_voided:
        sql.append("AND p.voided_at IS NULL")
    if site_id:
        sql.append("AND e.location_id = ?")
        args.append(site_id)
    if employee_id:
        sql.append("AND p.employee_id = ?")
        args.append(employee_id)
    if category:
        sql.append("AND e.category = ?")
        args.append(category)
    if start:
        sql.append("AND p.ts >= ?")
        args.append(start + "T00:00:00")
    if end:
        sql.append("AND p.ts <= ?")
        args.append(end + "T23:59:59")
    if results in RESULT_FILTERS:
        sql.append("AND " + RESULT_FILTERS[results][1])
    sql.append("ORDER BY p.ts DESC, p.id DESC")
    if limit:
        sql.append("LIMIT ?")
        args.append(int(limit))
    return get_db().execute(" ".join(sql), args).fetchall()


def hours_report(employee_id=None, start=None, end=None, until=None, category=None, site_id=None):
    """Pair IN/OUT punches into shifts and total them per employee.

    An IN with no matching OUT counts as an open shift (measured up to ``until``,
    default now) and is flagged so it can be corrected.
    """
    until = until or now()
    rows = sorted(query_punches(employee_id, start, end, category=category, site_id=site_id), key=lambda r: (r["ts"], r["id"]))
    per_emp = defaultdict(list)
    for r in rows:
        per_emp[r["employee_id"]].append(r)

    report = []
    for emp_id, punches in per_emp.items():
        shifts, open_in, orphan_outs = [], None, 0
        for p in punches:
            if p["direction"] == "IN":
                if open_in is not None:  # IN without OUT, followed by another IN
                    shifts.append({"in": open_in["ts"], "out": None, "seconds": 0, "missing_out": True})
                open_in = p
            else:
                if open_in is None:
                    orphan_outs += 1
                    continue
                secs = int((parse(p["ts"]) - parse(open_in["ts"])).total_seconds())
                shifts.append({"in": open_in["ts"], "out": p["ts"], "seconds": secs, "missing_out": False})
                open_in = None
        if open_in is not None:
            secs = max(0, int((until - parse(open_in["ts"])).total_seconds()))
            shifts.append({"in": open_in["ts"], "out": None, "seconds": secs,
                           "missing_out": False, "open": True})
        report.append({
            "employee_id": emp_id,
            "name": punches[0]["name"],
            "category": punches[0]["category"],
            "shifts": shifts,
            "total_seconds": sum(s["seconds"] for s in shifts),
            "issues": sum(1 for s in shifts if s["missing_out"]) + orphan_outs,
        })
    report.sort(key=lambda r: r["name"].lower())
    return report


def format_duration(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    return f"{h}h {m:02d}m"
