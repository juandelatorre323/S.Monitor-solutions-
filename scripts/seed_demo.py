"""Fill an empty database with made-up sample data for user testing.

    TIMECLOCK_DB=instance/user-testing.db python scripts/seed_demo.py

Creates two sites, an admin, staff with Staff Log logins, residents, a day of scans, an
approved movement plan, medications and headcount times. Every name is invented: never load
this into a database that holds real records. The script refuses to run on a database that
already has people in it.

Passwords are generated fresh each run, printed once and saved to instance/demo-logins.txt so
you can share them with your testers. Delete that file when testing ends.
"""
import os
import secrets
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from werkzeug.security import generate_password_hash  # noqa: E402

from timeclock import clock, create_app  # noqa: E402
from timeclock.db import fmt, get_db, now  # noqa: E402

WORDS = ["harbor", "lantern", "meadow", "copper", "willow", "river", "granite", "maple", "summit", "cedar",
         "orchard", "beacon", "prairie", "falcon", "timber", "garnet"]


def password():
    """Three random words and two digits, e.g. Copper-maple-beacon-47 (meets the password policy)."""
    words = [secrets.choice(WORDS) for _ in range(3)]
    return "-".join([words[0].title(), *words[1:]]) + f"-{secrets.randbelow(90) + 10}"


def main():
    app = create_app()
    with app.app_context():
        db = get_db()
        if db.execute("SELECT COUNT(*) FROM employees").fetchone()[0] or \
                db.execute("SELECT COUNT(*) FROM admins").fetchone()[0]:
            sys.exit("This database already has people or admins in it. Sample data is only loaded into an empty "
                     "database. Point TIMECLOCK_DB at a new file, e.g. instance/user-testing.db.")
        at = fmt(now())
        logins = []

        # Sites: the default "Main Site" exists already; add a second one.
        db.execute("UPDATE locations SET name = 'Main Site', count_times = '00:00, 04:00, 08:00, 12:00, 16:00, 20:00'")
        db.execute("""INSERT INTO locations (name, code, address, phone, active, created_at, count_times)
                      VALUES ('Downtown Center', 'downtown', '200 Market St', '555-0100', 1, ?,
                              '00:00, 06:00, 12:00, 18:00')""", (at,))

        # Admin account.
        pw = password()
        db.execute("""INSERT INTO admins (username, name, password_hash, created_by, created_at, password_changed_at)
                      VALUES ('admin.demo', 'Demo Administrator', ?, 'seed script', ?, ?)""",
                   (generate_password_hash(pw), at, at))
        logins.append(("Admin", "/admin/login", "admin.demo", pw))

        # People: (name, tag, category, site, Staff Log username or None)
        people = [
            ("Avery Collins", "DEMO01", "administrative", 1, "acollins"),
            ("Jordan Blake", "DEMO02", "case_manager", 1, "jblake"),
            ("Sam Rivera", "DEMO03", "security_monitor", 1, "srivera"),
            ("Taylor Kim", "DEMO04", "security_monitor", 2, "tkim"),
            ("Chris Doyle", "DEMO10", "in_house_resident", 1, None),
            ("Mason Price", "DEMO11", "in_house_resident", 1, None),
            ("Eli Turner", "DEMO12", "in_house_resident", 1, None),
            ("Noah Grant", "DEMO13", "in_house_resident", 1, None),
            ("Owen Hayes", "DEMO14", "home_detention_resident", 1, None),
            ("Leo Martin", "DEMO20", "in_house_resident", 2, None),
            ("Ryan Ellis", "DEMO21", "in_house_resident", 2, None),
            ("Cole Foster", "DEMO22", "home_detention_resident", 2, None),
        ]
        ids = {}
        for name, tag, cat, site, user in people:
            ids[name] = db.execute("""INSERT INTO employees (name, tag_uid, category, active, created_at, location_id)
                                      VALUES (?, ?, ?, 1, ?, ?)""", (name, tag, cat, at, site)).lastrowid
            if user:
                pw = password()
                db.execute("UPDATE employees SET username = ?, password_hash = ?, password_changed_at = ? WHERE id = ?",
                           (user, generate_password_hash(pw), at, ids[name]))
                logins.append((f"{name} ({cat.replace('_', ' ')})", "/staff/login", user, pw))
        db.commit()

        # Scans: staff and residents arrive this morning; one resident leaves for work.
        start = now().replace(hour=6, minute=0, second=0)
        if start > now():
            start -= timedelta(days=1)
        minute = 0
        for name, tag, cat, site, _ in people:
            if cat != "home_detention_resident":
                clock.record_scan(tag, 0, at=start + timedelta(minutes=minute), site_id=site)
                minute += 3
        plan_day = start.strftime("%Y-%m-%d")
        db.execute("""INSERT INTO movement_plans (employee_id, plan_date, depart_time, return_time, destination, address,
                                                  purpose, transport, contact_phone, status, created_by, created_at)
                      VALUES (?, ?, '07:00', '15:30', 'Harbor Freight Warehouse', '88 Dock Rd', 'Employment', 'Bus',
                              '555-0142', 'APPROVED', 'Jordan Blake', ?)""", (ids["Mason Price"], plan_day, at))
        db.commit()
        clock.record_scan("DEMO11", 0, at=start + timedelta(hours=1, minutes=2), site_id=1)

        # Medications.
        meds = [
            ("Chris Doyle", "Sertraline", "50 mg", "1 tablet", "Once daily", "08:00", "Depression", 0),
            ("Chris Doyle", "Ibuprofen", "200 mg", "2 tablets", "As needed (PRN)", "", "Pain", 0),
            ("Eli Turner", "Buprenorphine/naloxone", "8 mg/2 mg", "1 film", "Once daily", "07:00",
             "Opioid use disorder (MAT)", 1),
            ("Noah Grant", "Metformin", "500 mg", "1 tablet", "Twice daily", "08:00, 20:00", "Type 2 diabetes", 0),
        ]
        for who, name, strength, dose, freq, times, reason, controlled in meds:
            db.execute("""INSERT INTO medications (employee_id, name, strength, dose, route, frequency, times, reason,
                                                   prescriber, start_date, controlled, storage, created_by, created_at)
                          VALUES (?, ?, ?, ?, 'Oral', ?, ?, ?, 'Dr. Sample', ?, ?, 'staff', 'seed script', ?)""",
                       (ids[who], name, strength, dose, freq, times, reason, plan_day, controlled, at))
        db.execute("""INSERT INTO medication_profiles (employee_id, allergies, notes, updated_by, updated_at)
                      VALUES (?, 'Penicillin (rash)', '', 'seed script', ?)""", (ids["Chris Doyle"], at))
        db.commit()

    path = os.path.join(app.instance_path, "demo-logins.txt")
    with open(path, "w") as f:
        f.write("Sample logins for user testing (made-up people). Delete this file when testing ends.\n\n")
        for role, page, user, pw in logins:
            f.write(f"{role}\n  sign in at {page}\n  username: {user}\n  password: {pw}\n\n")
        f.write("Kiosk: type a tag such as DEMO10 into the kiosk's manual entry box to scan a resident.\n")
    os.chmod(path, 0o600)
    print(open(path).read())
    print(f"Saved to {path}")


if __name__ == "__main__":
    main()
