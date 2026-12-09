"""Archiving people and transferring them between sites.

Archive: for someone who has left the program. Every record about them is kept and stays searchable
(logs, reports, the audit log), but they leave the day-to-day lists, can't scan, and their badge is
released so it can be given to someone else. An archived person can be restored.

Transfer: moves a person to another site. Their past scans and log entries stay with the site they
happened at; from the transfer on, they belong to the new site. Every transfer is kept on record.
"""
from .db import fmt, get_db, now
from .security import actor_name, audit

ARCHIVED_TAG_PREFIX = "ARCHIVED-"   # normalize_uid() drops the dash, so no reader can ever match it

SCHEMA = """
CREATE TABLE IF NOT EXISTS site_transfers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id      INTEGER NOT NULL REFERENCES employees(id),
    from_location_id INTEGER NOT NULL REFERENCES locations(id),
    to_location_id   INTEGER NOT NULL REFERENCES locations(id),
    reason           TEXT NOT NULL,
    transferred_at   TEXT NOT NULL,
    transferred_by   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_site_transfers_emp ON site_transfers(employee_id, transferred_at);
"""


def migrate(db):
    have = {r["name"] for r in db.execute("PRAGMA table_info(employees)")}
    for col in ("archived_at TEXT", "archived_by TEXT", "archive_reason TEXT", "archived_tag TEXT"):
        if col.split()[0] not in have:
            db.execute(f"ALTER TABLE employees ADD COLUMN {col}")
    db.executescript(SCHEMA)


def archive_blocker(emp):
    """Why this person can't be archived right now, or None."""
    db = get_db()
    last = db.execute("""SELECT direction FROM punches WHERE employee_id = ? AND voided_at IS NULL
                         ORDER BY ts DESC, id DESC LIMIT 1""", (emp["id"],)).fetchone()
    if last and last["direction"] == "IN":
        return (f"{emp['name']} is onsite. Record their offsite scan first (they scan out, or add it under "
                "Logs), then archive them.")
    case = db.execute("SELECT id FROM unaccounted WHERE employee_id = ? AND status != 'CLOSED' ORDER BY id LIMIT 1",
                      (emp["id"],)).fetchone()
    if case:
        return f"{emp['name']} has an open unaccounted case (#{case['id']}). Close it before archiving them."
    return None


def archive(emp, reason):
    """(ok, message)."""
    reason = (reason or "").strip()
    if emp["archived_at"]:
        return False, f"{emp['name']} is already archived."
    if not reason:
        return False, "Give a reason for archiving, for example “Released 12/09/2026” or “Transferred to another program”."
    blocker = archive_blocker(emp)
    if blocker:
        return False, blocker
    db = get_db()
    db.execute("""UPDATE employees SET active = 0, archived_at = ?, archived_by = ?, archive_reason = ?,
                  archived_tag = tag_uid, tag_uid = ? WHERE id = ?""",
               (fmt(now()), actor_name(), reason[:300], f"{ARCHIVED_TAG_PREFIX}{emp['id']}", emp["id"]))
    db.commit()
    audit("employee_archived", "employees", emp["id"], {"reason": reason[:300], "released_tag": emp["tag_uid"]},
          site_id=emp["location_id"])
    return True, (f"Archived {emp['name']}. Their records are kept; badge {emp['tag_uid']} is released and can be "
                  "given to someone else.")


def restore(emp):
    """(ok, message). The old badge comes back if nobody else has it."""
    if not emp["archived_at"]:
        return False, f"{emp['name']} isn't archived."
    db = get_db()
    old = emp["archived_tag"]
    taken = old and db.execute("SELECT name FROM employees WHERE tag_uid = ? AND id != ?",
                               (old, emp["id"])).fetchone()
    tag = emp["tag_uid"] if (taken or not old) else old
    db.execute("""UPDATE employees SET active = 1, archived_at = NULL, archived_by = NULL, archive_reason = NULL,
                  archived_tag = NULL, tag_uid = ? WHERE id = ?""", (tag, emp["id"]))
    db.commit()
    audit("employee_restored", "employees", emp["id"], {"tag": tag, "was_archived": emp["archived_at"]},
          site_id=emp["location_id"])
    if taken:
        return True, (f"Restored {emp['name']}. Their old badge {old} now belongs to {taken['name']}, "
                      "so give them a new badge: scan it into the Tag ID field below and save.")
    return True, f"Restored {emp['name']} with badge {tag}."


def transfer(emp, to_site, reason):
    """(ok, message). `to_site` is a locations row or None."""
    reason = (reason or "").strip()
    if emp["archived_at"]:
        return False, f"{emp['name']} is archived. Restore them before transferring them."
    if to_site is None:
        return False, "Pick the site to transfer them to."
    if to_site["id"] == emp["location_id"]:
        return False, f"{emp['name']} is already at {to_site['name']}."
    if not to_site["active"]:
        return False, f"{to_site['name']} is inactive. Pick an active site."
    if not reason:
        return False, "Give a reason for the transfer."
    db = get_db()
    db.execute("""INSERT INTO site_transfers (employee_id, from_location_id, to_location_id, reason,
                  transferred_at, transferred_by) VALUES (?, ?, ?, ?, ?, ?)""",
               (emp["id"], emp["location_id"], to_site["id"], reason[:300], fmt(now()), actor_name()))
    db.execute("UPDATE employees SET location_id = ? WHERE id = ?", (to_site["id"], emp["id"]))
    db.commit()
    audit("employee_transferred", "employees", emp["id"],
          {"from": emp["location_id"], "to": to_site["id"], "reason": reason[:300]}, site_id=to_site["id"])
    # The old site's audit trail shows the person leaving, too.
    audit("employee_transferred_out", "employees", emp["id"],
          {"to": to_site["id"], "reason": reason[:300]}, site_id=emp["location_id"])
    return True, f"Transferred {emp['name']} to {to_site['name']}."


def transfers(emp_id):
    return get_db().execute("SELECT * FROM site_transfers WHERE employee_id = ? ORDER BY transferred_at DESC, id DESC",
                            (emp_id,)).fetchall()
