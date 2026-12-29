import re
from datetime import datetime, timedelta

import pytest

from timeclock import clock, create_app
from timeclock.db import CATEGORY_LABELS, get_db, init_db


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"),
                       "SECRET_KEY": "test", "ADMIN_PASSWORD": "pw", "DEBOUNCE_SECONDS": 10,
                       "FORCE_PASSWORD_CHANGE": False})


@pytest.fixture
def client(app):
    return app.test_client()


def add_emp(app, name, uid, active=1):
    with app.app_context():
        db = get_db()
        db.execute("INSERT INTO employees (name, tag_uid, active, created_at) VALUES (?, ?, ?, '2026-01-01T00:00:00')",
                   (name, uid, active))
        db.commit()


def scan(app, uid, at):
    with app.app_context():
        return clock.record_scan(uid, app.config["DEBOUNCE_SECONDS"], at=at)


T0 = datetime(2026, 11, 27, 8, 0, 0)


def test_toggle_in_out_and_shift(app):
    add_emp(app, "Ana", "04A1B2C3")
    assert scan(app, "04a1b2c3", T0)["status"] == "in"
    r = scan(app, "04:A1:B2:C3", T0 + timedelta(hours=8, minutes=30))
    assert r["status"] == "out" and r["shift_seconds"] == 8.5 * 3600
    assert r["category_label"] == "Administrative / Case Managers"
    assert scan(app, "04A1B2C3", T0 + timedelta(hours=9))["status"] == "in"


def test_debounce(app):
    add_emp(app, "Ana", "AAA")
    scan(app, "AAA", T0)
    assert scan(app, "AAA", T0 + timedelta(seconds=3))["status"] == "duplicate"
    assert scan(app, "AAA", T0 + timedelta(seconds=11))["status"] == "out"


def test_unknown_and_inactive(app):
    add_emp(app, "Old", "DEAD", active=0)
    assert scan(app, "BEEF", T0)["status"] == "unknown"
    scan(app, "BEEF", T0 + timedelta(minutes=1))
    with app.app_context():
        row = get_db().execute("SELECT count FROM unknown_scans WHERE tag_uid='BEEF'").fetchone()
    assert row["count"] == 2
    assert scan(app, "DEAD", T0)["status"] == "inactive"
    assert scan(app, "  ", T0)["status"] == "invalid"


def test_hours_report_flags_missing_out(app):
    add_emp(app, "Ana", "A1")
    scan(app, "A1", T0)                                   # IN
    scan(app, "A1", T0 + timedelta(hours=4))              # OUT  (4h)
    with app.app_context():                               # forgotten OUT: two INs in a row
        db = get_db()
        db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (1,'IN','2026-11-28T08:00:00')")
        db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (1,'IN','2026-11-29T08:00:00')")
        db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (1,'OUT','2026-11-29T10:00:00')")
        db.commit()
        (r,) = clock.hours_report(start="2026-11-27", end="2026-11-29")
    assert r["total_seconds"] == 6 * 3600
    assert r["issues"] == 1


def test_api_scan_endpoint(client, app):
    add_emp(app, "Ana", "XYZ")
    r = client.post("/api/scan", json={"uid": "xyz"})
    assert r.status_code == 200 and r.json["status"] == "in" and r.json["name"] == "Ana"
    # names are hidden from anyone who isn't signed in or at an approved kiosk
    r = client.get("/api/present")
    assert r.status_code == 403 and "Ana" not in r.get_data(as_text=True)
    assert "Names are hidden" in client.get("/").get_data(as_text=True)
    login(client)
    assert client.get("/api/present").json[0]["name"] == "Ana"
    assert "Names are hidden" not in client.get("/").get_data(as_text=True)
    assert client.post("/api/scan", json={"uid": ""}).status_code == 400


def test_scan_key(app):
    app.config["SCAN_API_KEY"] = "s3cret"
    c = app.test_client()
    assert c.post("/api/scan", json={"uid": "X"}).status_code == 401
    assert c.post("/api/scan", json={"uid": "X"}, headers={"X-Scan-Key": "s3cret"}).status_code == 200


ADMIN_PW = "Harbor-lantern-quiet-7"
STAFF_PW = "Blue-meadow-river-42"


def login(client, username="boss", password=ADMIN_PW):
    """Sign in as an admin, creating the first admin account (with the setup key) if needed."""
    html = client.get("/admin/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    if "setup_key" in html:
        r = client.post("/admin/login", data={"setup_key": "pw", "name": "Pat Boss", "username": username,
                                              "password": password, "confirm": password, "accept": "1",
                                              "csrf": token})
    else:
        r = client.post("/admin/login", data={"username": username, "password": password, "accept": "1",
                                              "csrf": token})
    assert r.status_code == 302 and "/admin" in r.headers["Location"], r.get_data(as_text=True)
    return token


def test_admin_requires_login(client):
    assert client.get("/admin").status_code == 302
    assert client.get("/admin/export.csv").status_code == 302


def test_admin_flow(client, app):
    token = login(client)
    client.post("/api/scan", json={"uid": "NEW1"})                    # unknown tag
    assert "Unregistered Tags" in client.get("/admin").get_data(as_text=True)
    r = client.post("/admin/employees", data={"name": "Ben", "tag_uid": "new1", "csrf": token})
    assert r.status_code == 302
    assert "Unregistered Tags" not in client.get("/admin").get_data(as_text=True)  # cleared
    assert client.post("/api/scan", json={"uid": "NEW1"}).json["status"] == "in"
    # duplicate tag rejected
    client.post("/admin/employees", data={"name": "Dup", "tag_uid": "NEW1", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 1
    # manual punch + csv
    client.post("/admin/punches", data={"employee_id": 1, "direction": "OUT",
                                        "ts": "2099-01-01T17:00", "csrf": token})
    csv_text = client.get("/admin/export.csv?start=2099-01-01&end=2099-01-01").get_data(as_text=True)
    assert "Ben,Administrative / Case Managers,NEW1,Offsite,01/01/2099 17:00,Manual Entry" in csv_text
    assert client.get("/admin/logs").status_code == 200
    assert client.get("/admin/employees/1").status_code == 200


def test_csrf_required(client):
    login(client)
    assert client.post("/admin/employees", data={"name": "X", "tag_uid": "Y"}).status_code == 400


def test_categories(client, app):
    token = login(client)
    for name, uid, cat in [("Ana", "A1", "administrative"), ("Sam", "S1", "security_monitor"),
                           ("Rex", "R1", "home_detention_resident")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    # invalid category rejected
    client.post("/admin/employees", data={"name": "Bad", "tag_uid": "B1", "category": "nope", "csrf": token})
    with app.app_context():
        rows = {r["name"]: r["category"] for r in get_db().execute("SELECT name, category FROM employees")}
    assert rows == {"Ana": "administrative", "Sam": "security_monitor", "Rex": "home_detention_resident"}

    for uid in ("A1", "S1", "R1"):
        client.post("/api/scan", json={"uid": uid})
    present = {p["name"]: p["category_label"] for p in client.get("/api/present").json}
    assert present["Rex"] == "Home Detention Residents"

    client.get("/admin")  # consume flash messages
    html = client.get("/admin/employees?category=security_monitor").get_data(as_text=True)
    assert "Sam" in html and "Ana" not in html
    csv_text = client.get("/admin/export.csv?category=administrative").get_data(as_text=True)
    assert "Ana,Administrative / Case Managers,A1,Onsite" in csv_text and "Sam" not in csv_text
    html = client.get("/admin/logs?category=home_detention_resident").get_data(as_text=True)
    assert "<td>Rex</td>" in html and "<td>Sam</td>" not in html

    # change category on edit
    client.post("/admin/employees/1", data={"name": "Ana", "tag_uid": "A1", "category": "in_house_resident",
                                            "active": "on", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT category FROM employees WHERE id=1").fetchone()[0] == "in_house_resident"


def test_existing_database_gets_category_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
                "tag_uid TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)")
    con.execute("INSERT INTO employees (name, tag_uid, created_at) VALUES ('Old', 'OLD1', '2026-01-01T00:00:00')")
    con.commit(); con.close()
    app = create_app({"TESTING": True, "DATABASE": str(path), "SECRET_KEY": "x"})
    with app.app_context():
        assert get_db().execute("SELECT category FROM employees").fetchone()[0] == "administrative"


def test_24_hour_times(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Eve", "tag_uid": "E1", "category": "administrative", "csrf": token})
    client.post("/admin/punches", data={"employee_id": 1, "direction": "IN", "date": "2099-02-03",
                                        "time": "17:45", "csrf": token})
    html = client.get("/admin/logs?start=2099-02-03&end=2099-02-03").get_data(as_text=True)
    assert "17:45" in html
    assert " PM" not in html and " AM" not in html
    with app.app_context():
        assert get_db().execute("SELECT ts FROM punches").fetchone()[0] == "2099-02-03T17:45:00"


def csrf_from(client, url):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(url).get_data(as_text=True)).group(1)


def staff_login(app, username, password):
    c = app.test_client()
    token = csrf_from(c, "/staff/login")
    r = c.post("/staff/login", data={"username": username, "password": password, "accept": "1", "csrf": token})
    return c, r


def test_staff_log_access(client, app):
    token = login(client)
    people = [("Ana", "A1", "administrative"), ("Cal", "C1", "administrative"), ("Sue", "S1", "security_monitor"),
              ("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident")]
    for name, uid, cat in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    client.post("/api/scan", json={"uid": "H1"})

    # all three staff categories can be given a login and see the log
    for emp_id, user in [(1, "ana"), (2, "cal"), (3, "sue")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
        c, r = staff_login(app, user.upper(), STAFF_PW)   # username is case-insensitive
        assert r.status_code == 302, user
        html = c.get("/staff").get_data(as_text=True)
        assert "Staff Log" in html and "<td>Hal</td>" in html and "Onsite" in html
        # read-only: no admin pages
        assert c.get("/admin").status_code == 302
        assert c.get("/admin/logs").status_code == 302

    # residents can't get a login
    client.post("/admin/employees/4", data={"action": "set_login", "username": "ivy",
                                           "password": STAFF_PW, "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT username FROM employees WHERE id=4").fetchone()[0] is None

    # wrong password, short password, duplicate username
    assert staff_login(app, "ana", "nope")[1].status_code == 200
    client.post("/admin/employees/2", data={"action": "set_login", "username": "cal2",
                                           "password": "short", "csrf": token})
    client.post("/admin/employees/2", data={"action": "set_login", "username": "ANA",
                                           "password": "", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT username FROM employees WHERE id=2").fetchone()[0] == "cal"

    # moving someone out of a staff category ends access immediately, even mid-session
    c, _ = staff_login(app, "sue", STAFF_PW)
    assert c.get("/staff").status_code == 200
    client.post("/admin/employees/3", data={"name": "Sue", "tag_uid": "S1", "category": "in_house_resident",
                                           "active": "on", "csrf": token})
    assert c.get("/staff").status_code == 302
    assert staff_login(app, "sue", STAFF_PW)[1].status_code == 200

    # deactivating ends access; removing the login does too
    client.post("/admin/employees/1", data={"name": "Ana", "tag_uid": "A1", "category": "administrative",
                                           "csrf": token})  # active unchecked
    assert staff_login(app, "ana", STAFF_PW)[1].status_code == 200
    client.post("/admin/employees/2", data={"action": "remove_login", "csrf": token})
    assert staff_login(app, "cal", STAFF_PW)[1].status_code == 200


def test_staff_log_requires_login(client):
    assert client.get("/staff").status_code == 302
    login(client)
    assert client.get("/staff").status_code == 200   # admin can view it too


def test_ba_ua_results(client, app):
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
                           ("Sue", "S1", "security_monitor")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for uid in ("I1", "H1", "S1"):
        client.post("/api/scan", json={"uid": uid})          # punches 1, 2, 3
    client.post("/admin/employees/3", data={"action": "set_login", "username": "sue",
                                           "password": STAFF_PW, "csrf": token})

    # check boxes render for residents only
    html = client.get("/admin/logs").get_data(as_text=True)
    assert 'form="tests-1"' in html and 'form="tests-2"' in html and 'form="tests-3"' not in html

    # staff member records results via the Staff Log
    staff, _ = staff_login(app, "sue", STAFF_PW)
    stoken = csrf_from(staff, "/staff")
    assert 'form="tests-2"' in staff.get("/staff").get_data(as_text=True)
    r = staff.post("/punches/1/tests", data={"ba": "NEG", "ua": "POS", "csrf": stoken},
                   headers={"X-Requested-With": "fetch"})
    assert r.json == {"ok": True, "ba": "NEG", "ua": "POS", "by": "Sue", "at": r.json["at"], "ua_changed": True}
    # admin records too; unticking leaves it untested
    client.post("/punches/2/tests", data={"ba": "POS", "csrf": token})
    with app.app_context():
        rows = {r["id"]: (r["ba_result"], r["ua_result"], r["tests_by"])
                for r in get_db().execute("SELECT * FROM punches")}
    assert rows[1] == ("NEG", "POS", "Sue") and rows[2] == ("POS", None, "Pat Boss")

    # not allowed: staff scans, bad values, signed-out users, missing token
    assert staff.post("/punches/3/tests", data={"ba": "POS", "csrf": stoken},
                      headers={"X-Requested-With": "fetch"}).status_code == 400
    assert staff.post("/punches/1/tests", data={"ba": "MAYBE", "csrf": stoken}).status_code == 400
    assert app.test_client().post("/punches/1/tests", data={"ba": "POS"}).status_code in (302, 400)
    anon = app.test_client(); atoken = csrf_from(anon, "/staff/login")
    assert anon.post("/punches/1/tests", data={"ba": "POS", "csrf": atoken}).status_code == 302

    csv_text = client.get("/admin/export.csv").get_data(as_text=True)
    assert "Ivy,In House Residents,I1,Onsite," in csv_text and ",Badge Scan,Negative,Positive,Sue," in csv_text


def test_secondary_log(client, app):
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
                           ("Cal", "C1", "administrative")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    client.post("/admin/employees/3", data={"action": "set_login", "username": "cal",
                                           "password": STAFF_PW, "csrf": token})
    staff, _ = staff_login(app, "cal", STAFF_PW)
    st = csrf_from(staff, "/staff")

    # staff logs a vehicle search with a result, and a bag check with no result yet
    staff.post("/secondary", data={"employee_id": 1, "kind": "vehicle_search", "date": "2026-11-20",
                                   "time": "21:15", "result": "CLEAR", "note": "plate ABC123", "searched_by": 3,
                                   "csrf": st})
    staff.post("/secondary", data={"employee_id": 2, "kind": "bag_check", "date": "2026-11-21",
                                   "time": "09:05", "csrf": st})
    # rejected: staff member as subject, bad time, result from the other type
    staff.post("/secondary", data={"employee_id": 3, "kind": "bag_check", "date": "2026-11-21",
                                   "time": "09:05", "csrf": st})
    staff.post("/secondary", data={"employee_id": 1, "kind": "official_call", "date": "2026-11-21",
                                   "time": "9am", "csrf": st})
    staff.post("/secondary", data={"employee_id": 1, "kind": "official_call", "date": "2026-11-21",
                                   "time": "10:00", "csrf": st})                    # calls have their own log
    staff.post("/secondary", data={"employee_id": 1, "kind": "bag_check", "date": "2026-11-21",
                                   "time": "10:00", "result": "VERIFIED", "csrf": st})
    with app.app_context():
        rows = [dict(r) for r in get_db().execute("SELECT * FROM secondary_log ORDER BY id")]
    assert len(rows) == 2
    assert rows[0]["ts"] == "2026-11-20T21:15:00" and rows[0]["result"] == "CLEAR" and rows[0]["created_by"] == "Cal"
    assert rows[1]["result"] is None

    # tick a result later
    r = staff.post("/secondary/2/result", data={"result": "FOUND", "csrf": st},
                   headers={"X-Requested-With": "fetch"})
    assert r.json["ok"] and r.json["by"] == "Cal"
    assert staff.post("/secondary/2/result", data={"result": "VERIFIED", "csrf": st}).status_code == 400

    html = staff.get("/staff?start=2026-11-01&end=2026-11-30").get_data(as_text=True)
    assert "plate ABC123" in html and "Bag Check" in html and "Export CSV" not in html
    html = staff.get("/staff?start=2026-11-01&end=2026-11-30&type=vehicle_search").get_data(as_text=True)
    assert "<td>Ivy</td>" in html and "<td>Hal</td>" not in html

    # staff can't void or export; admin can
    assert staff.post("/secondary/1/void", data={"reason": "x", "csrf": st}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM secondary_log WHERE voided_at IS NULL").fetchone()[0] == 2
    csv_text = client.get("/admin/secondary.csv").get_data(as_text=True)
    assert "Ivy,In House Residents,Main Site,Vehicle Search,11/20/2026 21:15,Clear,plate ABC123,Cal" in csv_text
    assert "Hal,Home Detention Residents,Main Site,Bag Check,11/21/2026 09:05,Contraband found" in csv_text
    client.post("/secondary/1/void", data={"reason": "", "csrf": token})               # a reason is required
    client.post("/secondary/1/void", data={"reason": "Wrong resident", "csrf": token})
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM secondary_log").fetchone()[0] == 2      # never deleted
        assert db.execute("SELECT voided_by, void_reason FROM secondary_log WHERE id = 1").fetchone()[:] == \
            ("Pat Boss", "Wrong resident")
    assert staff.post("/secondary/1/result", data={"result": "FOUND", "csrf": st}).status_code == 400
    assert "VOID · Pat Boss" in client.get("/staff?start=2026-11-01&end=2026-11-30").get_data(as_text=True)

    assert app.test_client().get("/staff").status_code == 302


def test_secondary_pat_down_and_bag_check(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})
    for kind, result in [("pat_down", "CLEAR"), ("bag_check", "FOUND")]:
        client.post("/secondary", data={"employee_id": 1, "kind": kind, "date": "2026-12-01",
                                        "time": "18:20", "result": result, "contraband_stored": "Locker 1",
                                        "csrf": token})
    with app.app_context():
        rows = [tuple(r) for r in get_db().execute("SELECT kind, result FROM secondary_log ORDER BY id")]
    assert rows == [("pat_down", "CLEAR"), ("bag_check", "FOUND")]
    html = client.get("/staff?type=bag_check&start=2026-12-01&end=2026-12-01").get_data(as_text=True)
    assert "Bag Check" in html and 'class="tests-cell positive"' in html
    csv_text = client.get("/admin/secondary.csv").get_data(as_text=True)
    assert "Pat Down,12/01/2026 18:20,Clear" in csv_text and "Bag Check,12/01/2026 18:20,Contraband found" in csv_text


def test_resident_scan_in_opens_checkin(client, app):
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
                           ("Cal", "C1", "administrative")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    client.post("/admin/employees/3", data={"action": "set_login", "username": "cal",
                                           "password": STAFF_PW, "csrf": token})
    staff, _ = staff_login(app, "cal", STAFF_PW)

    # Unattended kiosk: a resident's scan-in opens nothing.
    r = app.test_client().post("/api/scan", json={"uid": "H1"}).get_json()
    assert r["status"] == "in" and "checkin_url" not in r and "punch_id" not in r
    # Staff signed in at the kiosk: the resident's check-in opens; not for staff or for scan-outs.
    r = staff.post("/api/scan", json={"uid": "I1"}).get_json()
    assert r["status"] == "in" and r["checkin_url"] == "/checkin/2?embed=1"
    assert "checkin_url" not in staff.post("/api/scan", json={"uid": "C1"}).get_json()

    # The embedded page may be framed by this app only; the normal page not at all.
    page = staff.get("/checkin/2?embed=1")
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and page.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in page.headers["Content-Security-Policy"]
    assert "Ivy scanned in" in html and 'name="ba"' in html and 'name="kind"' in html
    assert 'id="checkin-done"' in html and 'class="topbar"' not in html
    full = staff.get("/checkin/2")
    assert full.headers["X-Frame-Options"] == "DENY" and 'class="topbar"' in full.get_data(as_text=True)
    assert staff.get("/checkin/3").status_code == 404                # Cal's own scan: not a resident
    assert app.test_client().get("/checkin/2").status_code == 302    # signed out

    # Pop-up notices: both residents' scan-ins until their BA/UA is recorded.
    names = lambda: [c["name"] for c in staff.get("/api/checkins").get_json()]
    assert sorted(names()) == ["Hal", "Ivy"]
    st = csrf_from(staff, "/checkin/2")
    assert staff.post("/punches/2/tests", data={"ba": "NEG", "ua": "", "csrf": st},
                      headers={"X-Requested-With": "fetch"}).get_json()["ok"]
    assert names() == ["Hal"]

    # Secondary Log from the check-in page goes back to it.
    r = staff.post("/secondary", data={"employee_id": 1, "kind": ["pat_down", "bag_check"],
                                       "result_pat_down": "CLEAR", "date": "2026-12-01", "time": "18:20",
                                       "csrf": st}, headers={"Referer": "http://localhost/checkin/2?embed=1"})
    assert r.headers["Location"].endswith("/checkin/2?embed=1")
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM secondary_log WHERE employee_id = 1").fetchone()[0] == 2


def test_secondary_multiple_types_at_once(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})
    client.post("/admin/employees", data={"name": "Sue", "tag_uid": "S1", "category": "security_monitor",
                                          "csrf": token})
    r = client.post("/secondary", data={"employee_id": 1, "kind": ["pat_down", "bag_check", "vehicle_search"],
                                        "searched_by": 2, "contraband_stored": "Locker 1",
                                        "result_pat_down": "CLEAR", "result_bag_check": "FOUND",
                                        "date": "2026-12-01", "time": "18:20", "note": "shift check",
                                        "csrf": token}, follow_redirects=True)
    assert "Pat Down, Bag Check, Vehicle Search logged for Ivy" in r.get_data(as_text=True)
    with app.app_context():
        rows = [tuple(r) for r in get_db().execute("SELECT kind, result, ts, note FROM secondary_log ORDER BY id")]
    assert rows == [("pat_down", "CLEAR", "2026-12-01T18:20:00", "shift check"),
                    ("bag_check", "FOUND", "2026-12-01T18:20:00", "shift check"),
                    ("vehicle_search", None, "2026-12-01T18:20:00", "shift check")]
    # No type ticked, or an unknown type / a result from another type: nothing is logged.
    client.post("/secondary", data={"employee_id": 1, "date": "2026-12-01", "time": "18:30", "csrf": token})
    client.post("/secondary", data={"employee_id": 1, "kind": ["pat_down", "bogus"], "date": "2026-12-01",
                                    "time": "18:30", "csrf": token})
    client.post("/secondary", data={"employee_id": 1, "kind": ["pat_down", "vehicle_search"],
                                    "result_vehicle_search": "VERIFIED", "date": "2026-12-01", "time": "18:30",
                                    "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM secondary_log").fetchone()[0] == 3


def test_staff_log_positive_filter(client, app):
    token = login(client)
    for name, uid in [("Ivy", "I1"), ("Hal", "H1"), ("Rex", "R1")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": "in_house_resident",
                                              "csrf": token})
        client.post("/api/scan", json={"uid": uid})                       # punches 1, 2, 3
    client.post("/punches/1/tests", data={"ba": "POS", "ua": "NEG", "csrf": token})
    client.post("/punches/2/tests", data={"ua": "POS", "csrf": token})
    client.post("/punches/3/tests", data={"ba": "NEG", "ua": "NEG", "csrf": token})

    def names(q):
        html = client.get("/staff" + q).get_data(as_text=True)
        return {n for n in ("Ivy", "Hal", "Rex") if f"<td>{n}</td>" in html}

    assert names("") == {"Ivy", "Hal", "Rex"}
    assert names("?results=positive") == {"Ivy", "Hal"}
    assert names("?results=ba_positive") == {"Ivy"}
    assert names("?results=ua_positive") == {"Hal"}
    assert names("?results=bogus") == {"Ivy", "Hal", "Rex"}


def test_admin_logs_positive_filter(client, app):
    token = login(client)
    for name, uid in [("Ivy", "I1"), ("Hal", "H1"), ("Rex", "R1")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": "home_detention_resident",
                                              "csrf": token})
        client.post("/api/scan", json={"uid": uid})                       # punches 1, 2, 3
    client.post("/punches/1/tests", data={"ba": "POS", "csrf": token})
    client.post("/punches/2/tests", data={"ua": "POS", "ba": "NEG", "csrf": token})

    def names(q):
        html = client.get("/admin/logs" + q).get_data(as_text=True)
        scans = html.split("<h2>Scans")[1]          # ignore the Hours table
        return {n for n in ("Ivy", "Hal", "Rex") if f"<td>{n}</td>" in scans}

    assert names("") == {"Ivy", "Hal", "Rex"}
    assert names("?results=positive") == {"Ivy", "Hal"}
    assert names("?results=ba_positive") == {"Ivy"}
    assert names("?results=ua_positive") == {"Hal"}
    assert "filtered by results" in client.get("/admin/logs?results=positive").get_data(as_text=True)

    r = client.get("/admin/export.csv?kind=punches&results=ba_positive")
    body = r.get_data(as_text=True)
    assert "Ivy" in body and "Hal" not in body and "Rex" not in body
    assert "ba-positive" in r.headers["Content-Disposition"]
    # the hours export ignores the results filter
    assert "Rex" in client.get("/admin/export.csv?kind=hours&results=ba_positive").get_data(as_text=True)


def plan_form(**kw):
    data = {"employee_id": 1, "plan_date": "2026-12-10", "depart_time": "07:30", "return_time": "16:00",
            "destination": "ABC Warehouse", "address": "1 Main St", "purpose": "Employment",
            "transport": "Bus", "contact_phone": "555-0100", "notes": "", "status": "APPROVED"}
    data.update(kw)
    return data


def test_movement_plans(client, app):
    token = login(client)
    people = [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
              ("Cal", "C1", "administrative"), ("Sue", "S1", "security_monitor")]
    for name, uid, cat in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(3, "cal"), (4, "sue")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    cm, _ = staff_login(app, "cal", STAFF_PW)
    sm, _ = staff_login(app, "sue", STAFF_PW)
    ct, stok = csrf_from(cm, "/movement"), csrf_from(sm, "/movement")

    # every resident is listed with an "Add plan" link for the case manager
    html = cm.get("/movement").get_data(as_text=True)
    assert "<td>Ivy</td>" in html and "<td>Hal</td>" in html and "<td>Cal</td>" not in html
    assert "/movement/new?resident=1" in html and "/movement/new?resident=2" in html

    # case manager adds plans for both residents
    assert cm.post("/movement/new", data=plan_form(csrf=ct)).status_code == 302
    cm.post("/movement/new", data=plan_form(employee_id=2, purpose="Court / legal", destination="Courthouse",
                                            status="PENDING", csrf=ct))
    with app.app_context():
        rows = [dict(r) for r in get_db().execute("SELECT * FROM movement_plans ORDER BY id")]
    assert len(rows) == 2 and rows[0]["created_by"] == "Cal" and rows[1]["status"] == "PENDING"

    # validation: staff member as subject, bad time, return before leave, missing destination
    for bad in [dict(employee_id=3), dict(depart_time="7am"), dict(return_time="06:00"), dict(destination="")]:
        cm.post("/movement/new", data=plan_form(csrf=ct, **bad))
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM movement_plans").fetchone()[0] == 2

    # case manager edits; the change is attributed
    cm.post("/movement/2", data=plan_form(employee_id=2, purpose="Court / legal", destination="Courthouse",
                                          return_time="13:00", status="APPROVED", csrf=ct))
    with app.app_context():
        r = get_db().execute("SELECT * FROM movement_plans WHERE id=2").fetchone()
    assert r["status"] == "APPROVED" and r["return_time"] == "13:00" and r["updated_by"] == "Cal"

    # copy pre-fills a new form (status back to Pending)
    html = cm.get("/movement/new?copy=1").get_data(as_text=True)
    assert 'value="ABC Warehouse"' in html and "Copy Of Ivy" in html

    # security monitor can view but not add, edit or delete
    assert sm.get("/movement").status_code == 200
    assert "Courthouse" in sm.get("/movement/2").get_data(as_text=True)
    assert "<fieldset disabled>" in sm.get("/movement/2").get_data(as_text=True)
    assert sm.get("/movement/new").status_code == 403
    assert sm.post("/movement/new", data=plan_form(csrf=stok)).status_code == 403
    assert sm.post("/movement/2", data=plan_form(destination="X", csrf=stok)).status_code == 403
    assert cm.post("/movement/2/delete", data={"csrf": ct}).status_code in (404, 405)   # plans are never deleted
    assert app.test_client().get("/movement").status_code == 302

    # filters
    html = cm.get("/movement?employee=2&start=2026-12-01&end=2026-12-31").get_data(as_text=True)
    assert "<td>Courthouse" in html and "<td>ABC Warehouse" not in html
    html = cm.get("/movement?status=PENDING&start=2026-12-01").get_data(as_text=True)
    assert "No movement plans in this range." in html

    # nobody can delete a plan, not even the admin: it's cancelled instead, keeping the history
    assert client.post("/movement/1/delete", data={"csrf": token}).status_code in (404, 405)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM movement_plans").fetchone()[0] == 2


def test_eta_log(client, app):
    token = login(client)
    people = [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
              ("Rex", "R1", "in_house_resident"), ("Sue", "S1", "security_monitor"),
              ("Cal", "C1", "administrative"), ("Ada", "A1", "administrative")]
    for name, uid, cat in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(4, "sue"), (5, "cal"), (6, "ada")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    with app.app_context():
        db = get_db()
        # approved plans: Ivy's is in the past (so she'll be overdue), Hal's in the future
        for emp, day, dep, ret in [(1, "2026-01-05", "07:30", "16:00"), (2, "2099-01-05", "09:00", "18:00")]:
            db.execute("""INSERT INTO movement_plans (employee_id, plan_date, depart_time, return_time, destination,
                          purpose, status, created_by, created_at)
                          VALUES (?, ?, ?, ?, 'Work', 'Employment', 'APPROVED', 'x', '2026-01-01T00:00:00')""",
                       (emp, day, dep, ret))
        for emp, ts in [(1, "2026-01-05T08:00:00"), (2, "2099-01-05T10:00:00"), (3, "2026-01-05T09:00:00"),
                        (4, "2026-01-05T09:00:00")]:   # Sue is staff: no ETA entry
            db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (?, 'OUT', ?)", (emp, ts))
        db.commit()

    sm, _ = staff_login(app, "sue", STAFF_PW)
    html = sm.get("/eta").get_data(as_text=True)
    out = html.split("<h2>Returned")[0]
    assert "Offsite Now (3)" in out and "<td>Sue" not in out
    assert "Overdue" in out and "No approved plan" in out and "On time" in out
    assert out.index("Ivy") < out.index("Rex") < out.index("Hal")        # overdue, no ETA, on time
    assert '<span>1</span>Residents Overdue' in client.get("/admin").get_data(as_text=True)

    # Administrative / Case Managers can use it too
    cm, _ = staff_login(app, "cal", STAFF_PW)
    assert cm.get("/eta").status_code == 200
    ad, _ = staff_login(app, "ada", STAFF_PW)
    assert ad.get("/eta").status_code == 200
    assert "ETA Log" in ad.get("/staff").get_data(as_text=True)
    assert app.test_client().get("/eta").status_code == 302

    st = csrf_from(sm, "/eta")
    with app.app_context():
        ivy = get_db().execute("SELECT id FROM eta_log WHERE employee_id = 1").fetchone()[0]
        rex = get_db().execute("SELECT id FROM eta_log WHERE employee_id = 3").fetchone()[0]

    # verify
    r = sm.post(f"/eta/{ivy}/verify", data={"verified": "1", "csrf": st}, headers={"X-Requested-With": "fetch"})
    assert r.json["ok"] and r.json["by"] == "Sue"

    # extend: needs a later time and a reason
    sm.post(f"/eta/{ivy}/extend", data={"date": "2026-01-05", "time": "15:00", "reason": "x", "csrf": st})
    sm.post(f"/eta/{ivy}/extend", data={"date": "2026-01-05", "time": "17:00", "reason": "", "csrf": st})
    sm.post(f"/eta/{ivy}/extend", data={"date": "2026-01-05", "time": "17:00", "reason": "Shift ran late",
                                        "csrf": st})
    # set an ETA where there was none
    cm.post(f"/eta/{rex}/extend", data={"date": "2026-01-05", "time": "12:00", "reason": "Called in",
                                        "csrf": csrf_from(cm, "/eta")})
    with app.app_context():
        db = get_db()
        row = db.execute("SELECT * FROM eta_log WHERE id = ?", (ivy,)).fetchone()
        assert row["eta"] == "2026-01-05T17:00:00" and row["original_eta"] == "2026-01-05T16:00:00"
        assert row["verified"] == 1 and row["verified_by"] == "Sue"
        assert db.execute("SELECT COUNT(*) FROM eta_extensions").fetchone()[0] == 2
        assert db.execute("SELECT eta FROM eta_log WHERE id = ?", (rex,)).fetchone()[0] == "2026-01-05T12:00:00"
        # Ivy comes back at 17:30: 30 minutes late
        db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (1, 'IN', '2026-01-05T17:30:00')")
        db.commit()
    html = sm.get("/eta?start=2026-01-01&end=2026-01-31").get_data(as_text=True)
    out, back = html.split("<h2>Returned")
    out = out.split("filters")[0]                     # just the Offsite table, not the filter dropdown
    assert "Ivy" not in out and "Late 30 min" in back and "originally Jan 05 16:00" in back
    with app.app_context():
        assert get_db().execute("SELECT returned_at FROM eta_log WHERE id = ?",
                                (ivy,)).fetchone()[0] == "2026-01-05T17:30:00"
    # can't extend once they're back
    sm.post(f"/eta/{ivy}/extend", data={"date": "2026-01-05", "time": "20:00", "reason": "x", "csrf": st})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM eta_extensions").fetchone()[0] == 2


def test_eta_follows_plan_changes_after_departure(client, app):
    token = login(client)
    for name, uid in [("Ivy", "I1"), ("Hal", "H1")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": "in_house_resident",
                                              "csrf": token})
    with app.app_context():
        db = get_db()
        # Ivy left with no plan; Hal left and is already back.
        for emp, d, ts in [(1, "OUT", "2026-01-05T08:00:00"), (2, "OUT", "2026-01-05T08:00:00"),
                           (2, "IN", "2026-01-05T09:00:00")]:
            db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (?, ?, ?)", (emp, d, ts))
        db.commit()

    def entry(emp):
        client.get("/eta")                                      # viewing the log brings it up to date
        with app.app_context():
            return dict(get_db().execute("SELECT plan_id, original_eta, eta FROM eta_log WHERE employee_id = ?",
                                         (emp,)).fetchone())

    def plan(emp, ret, status="APPROVED", plan_id=None):
        url = f"/movement/{plan_id}" if plan_id else "/movement/new"
        client.post(url, data={"employee_id": emp, "plan_date": "2026-01-05", "depart_time": "07:30",
                               "return_time": ret, "destination": "Work", "purpose": "Employment",
                               "status": status, "csrf": token})

    assert entry(1)["eta"] is None
    plan(1, "16:00")                                            # approved after she left
    assert entry(1) == {"plan_id": 1, "original_eta": "2026-01-05T16:00:00", "eta": "2026-01-05T16:00:00"}
    plan(1, "17:30", plan_id=1)                                 # return time changed
    assert entry(1)["eta"] == "2026-01-05T17:30:00"
    plan(1, "17:30", status="CANCELLED", plan_id=1)             # plan cancelled: no ETA
    assert entry(1) == {"plan_id": None, "original_eta": None, "eta": None}
    plan(1, "17:30", plan_id=1)

    # Hal's trip is over: a plan made afterwards doesn't rewrite it.
    plan(2, "12:00")
    assert entry(2)["eta"] is None

    # Once staff extend the ETA by hand, plan edits no longer move it.
    client.post("/eta/1/extend", data={"date": "2026-01-05", "time": "19:00", "reason": "Overtime",
                                       "csrf": token})
    plan(1, "18:00", plan_id=1)
    assert entry(1)["eta"] == "2026-01-05T19:00:00"

    with app.app_context():
        acts = [r[0] for r in get_db().execute(
            "SELECT actor_name FROM audit_log WHERE action = 'eta_plan_matched' AND entity_id = '1'")]
    assert len(acts) == 4 and set(acts) == {"System (movement plan)"}


def test_eta_uses_plan_for_rfid_scan(client, app):
    """A real kiosk scan opens an entry with the plan's return-by time."""
    from timeclock.db import now as real_now
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})
    t = real_now()
    with app.app_context():
        get_db().execute("""INSERT INTO movement_plans (employee_id, plan_date, depart_time, return_time,
                            destination, purpose, status, created_by, created_at)
                            VALUES (1, ?, '00:00', '23:59', 'Work', 'Employment', 'APPROVED', 'x', 'x')""",
                         (t.strftime("%Y-%m-%d"),))
        get_db().commit()
    client.post("/api/scan", json={"uid": "I1"})                  # onsite
    with app.app_context():                                        # backdate so the next scan isn't debounced
        get_db().execute("UPDATE punches SET ts = ?", ((t - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S"),))
        get_db().commit()
    assert client.post("/api/scan", json={"uid": "I1"}).json["status"] == "out"
    html = client.get("/eta").get_data(as_text=True)
    assert "Offsite Now (1)" in html and "23:59" in html


def test_logbook(client, app):
    from timeclock.db import now as real_now
    token = login(client)
    people = [("Ivy", "I1", "in_house_resident"), ("Sue", "S1", "security_monitor"), ("Ada", "A1", "administrative")]
    for name, uid, cat in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(2, "sue"), (3, "ada")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    sm, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sm, "/logbook")
    today = real_now().strftime("%Y-%m-%d")
    t = (real_now() - timedelta(minutes=30)).strftime("%H:%M") if real_now().hour or real_now().minute >= 30 else "00:00"

    # Ivy goes offsite (opens an ETA entry)
    client.post("/api/scan", json={"uid": "I1"})
    with app.app_context():
        get_db().execute("UPDATE punches SET direction = 'OUT'")
        get_db().commit()

    # onsite activity, no resident needed
    sm.post("/logbook", data={"kind": "onsite", "date": today, "time": t, "onsite_type": "Headcount / Wellness",
                              "details": "Headcount: 12 present", "csrf": st})
    # offsite verification, verified -> also ticks the ETA entry
    r = sm.post("/logbook", data={"kind": "offsite", "date": today, "time": t, "method": "Call to employer / destination",
                                  "employee_id": 1, "contact": "Supervisor 555-0100", "result": "VERIFIED",
                                  "details": "Confirmed at work", "csrf": st}, follow_redirects=True)
    assert "now marked Verified" in r.get_data(as_text=True)
    # rejected: offsite without resident, offsite for a staff member, future time, missing details
    bad = [dict(kind="offsite", method="Site visit", details="x"),
           dict(kind="offsite", method="Site visit", employee_id=2, details="x"),
           dict(kind="onsite", onsite_type="Incident", details="x", date="2099-01-01"),
           dict(kind="onsite", onsite_type="Incident", details="")]
    for b in bad:
        sm.post("/logbook", data={"date": today, "time": t, "csrf": st, **b})
    with app.app_context():
        db = get_db()
        rows = [dict(r) for r in db.execute("SELECT * FROM logbook ORDER BY id")]
        assert len(rows) == 2 and rows[1]["result"] == "VERIFIED" and rows[1]["created_by"] == "Sue"
        assert db.execute("SELECT verified, verified_by FROM eta_log").fetchone()[:] == (1, "Sue")

    html = sm.get("/logbook").get_data(as_text=True)
    assert "Headcount: 12 present" in html and "Confirmed at work" in html
    assert "System</span> Scan" in html and "ETA verified" in html        # system events included by default
    html = sm.get(f"/logbook?start={today}&kind=offsite").get_data(as_text=True)
    assert "Confirmed at work" in html and "Headcount: 12" not in html and "System</span>" not in html
    html = sm.get(f"/logbook?start={today}").get_data(as_text=True)        # system box unticked
    assert "System</span>" not in html and "Headcount: 12" in html

    # tick a result later
    r = sm.post("/logbook/2/result", data={"result": "UNVERIFIED", "csrf": st}, headers={"X-Requested-With": "fetch"})
    assert r.json["ok"]
    assert sm.post("/logbook/1/result", data={"result": "VERIFIED", "csrf": st}).status_code == 400   # onsite entry

    # every staff category can use it; only the admin can void, and voided entries stay visible
    ad, _ = staff_login(app, "ada", STAFF_PW)
    assert ad.get("/logbook").status_code == 200
    assert sm.post("/logbook/1/void", data={"reason": "x", "csrf": st}).status_code == 403
    client.post("/logbook/1/void", data={"reason": "Wrong count", "csrf": token})
    html = client.get("/logbook").get_data(as_text=True)
    assert "Headcount: 12 present" in html and "VOID" in html and "Wrong count" in html
    assert app.test_client().get("/logbook").status_code == 302


def test_incident_reports(client, app):
    token = login(client)
    people = [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
              ("Sue", "S1", "security_monitor"), ("Cal", "C1", "administrative")]
    for name, uid, cat in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(3, "sue"), (4, "cal")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    sm, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sm, "/logbook/incidents/new")
    good = {"date": "2026-01-10", "time": "21:15", "location": "Dorm B hallway", "type": "Altercation / fight",
            "severity": "HIGH", "description": "Ivy and Hal argued, Hal pushed Ivy.", "actions_taken": "Separated",
            "witnesses": "Sue (monitor)", "people": ["1", "2"], "injuries": "1", "injury_details": "Scraped elbow",
            "police": "", "medical": "1", "notified": ["Case manager", "Bogus"], "csrf": st}

    # validation: injuries ticked without details; staff member listed as involved; future time
    for bad in [dict(injury_details=""), dict(people=["3"]), dict(date="2099-01-01")]:
        r = sm.post("/logbook/incidents/new", data={**good, **bad})
        assert r.status_code == 200 and 'class="flash error"' in r.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 0

    r = sm.post("/logbook/incidents/new", data=good)
    assert r.status_code == 302 and r.headers["Location"].endswith("/logbook/incidents/1")
    with app.app_context():
        db = get_db()
        inc = db.execute("SELECT * FROM incidents").fetchone()
        assert inc["reported_by"] == "Sue" and inc["status"] == "OPEN" and inc["injuries"] == 1
        assert inc["notified"] == "Case manager"
        assert [r[0] for r in db.execute("SELECT employee_id FROM incident_people ORDER BY 1")] == [1, 2]
        lb = db.execute("SELECT * FROM logbook").fetchone()
        assert lb["incident_id"] == 1 and lb["category"] == "Incident" and lb["ts"] == "2026-01-10T21:15:00"
        assert "Involved: Hal, Ivy." in lb["details"]

    html = sm.get("/logbook?start=2026-01-10").get_data(as_text=True)
    assert "View Incident Report #1" in html
    html = sm.get("/logbook/incidents/1").get_data(as_text=True)
    assert "Scraped elbow" in html and "Dorm B hallway" in html and "Review</h2>" not in html   # monitor can't review

    # anyone can add an addendum; monitors can't review; case managers can, and need notes to close
    sm.post("/logbook/incidents/1/addendum", data={"text": "Hal apologised.", "csrf": st})
    assert sm.post("/logbook/incidents/1/review", data={"status": "CLOSED", "csrf": st}).status_code == 403
    cm, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cm, "/logbook/incidents/1")
    cm.post("/logbook/incidents/1/review", data={"status": "CLOSED", "review_notes": "", "csrf": ct})
    with app.app_context():
        assert get_db().execute("SELECT status FROM incidents").fetchone()[0] == "OPEN"
    cm.post("/logbook/incidents/1/review", data={"status": "CLOSED", "review_notes": "Both warned.", "csrf": ct})
    with app.app_context():
        db = get_db()
        inc = db.execute("SELECT * FROM incidents").fetchone()
        assert inc["status"] == "CLOSED" and inc["reviewed_by"] == "Cal" and inc["review_notes"] == "Both warned."
        assert [r[0] for r in db.execute("SELECT text FROM incident_addenda ORDER BY id")] == \
            ["Hal apologised.", "[Review] Status: Closed. Both warned."]

    # list filters
    assert "Altercation" in sm.get("/logbook/incidents?employee=2").get_data(as_text=True)
    assert "No incident reports match." in sm.get("/logbook/incidents?status=OPEN").get_data(as_text=True)
    assert app.test_client().get("/logbook/incidents").status_code == 302


def test_kiosk_overdue_alert(client, app):
    token = login(client)
    people = [("Ivy", "I1", "in_house_resident"), ("Sue", "S1", "security_monitor"),
              ("Cal", "C1", "administrative"), ("Hal", "H1", "home_detention_resident")]
    for name, uid, cat in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(2, "sue"), (3, "cal")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    with app.app_context():
        db = get_db()
        db.execute("""INSERT INTO movement_plans (employee_id, plan_date, depart_time, return_time, destination,
                      purpose, status, created_by, created_at)
                      VALUES (1, '2026-01-05', '07:30', '16:00', 'Work', 'Employment', 'APPROVED', 'x', 'x')""")
        db.execute("INSERT INTO punches (employee_id, direction, ts) VALUES (1, 'OUT', '2026-01-05T08:00:00')")
        db.commit()

    # nobody signed in: no banner, no feed, and residents' scans carry no overdue info
    anon = app.test_client()
    assert "overdue-banner" not in anon.get("/").get_data(as_text=True)
    assert anon.get("/api/overdue").status_code == 403
    assert "overdue" not in anon.post("/api/scan", json={"uid": "H1"}).json
    # case managers get the alert too, on their badge scan and when signed in
    r = anon.post("/api/scan", json={"uid": "C1"}).json
    assert r["status"] == "in" and [o["name"] for o in r["overdue"]] == ["Ivy"]
    cm, _ = staff_login(app, "cal", STAFF_PW)
    assert "overdue-banner" in cm.get("/").get_data(as_text=True)
    assert [o["name"] for o in cm.get("/api/overdue").json["overdue"]] == ["Ivy"]
    # and so does anyone else in Administrative / Case Managers
    ada_token = csrf_from(client, "/admin/employees")
    client.post("/admin/employees", data={"name": "Ada", "tag_uid": "A1", "category": "administrative",
                                          "csrf": ada_token})
    assert [o["name"] for o in anon.post("/api/scan", json={"uid": "A1"}).json["overdue"]] == ["Ivy"]

    # a security monitor's badge scan lists who is overdue
    r = anon.post("/api/scan", json={"uid": "S1"}).json
    assert r["status"] == "in" and [o["name"] for o in r["overdue"]] == ["Ivy"]
    assert r["overdue"][0]["minutes_late"] > 0 and r["overdue"][0]["verified"] is False

    # a signed-in security monitor (or admin) gets the live banner
    sm, _ = staff_login(app, "sue", STAFF_PW)
    html = sm.get("/").get_data(as_text=True)
    assert "overdue-banner" in html and "Overdue Alerts On" in html
    feed = sm.get("/api/overdue").json
    assert [o["name"] for o in feed["overdue"]] == ["Ivy"] and feed["eta_url"] == "/eta"
    assert client.get("/api/overdue").status_code == 200

    # once Ivy is back, the list is empty
    with app.app_context():
        get_db().execute("INSERT INTO punches (employee_id, direction, ts) VALUES (1, 'IN', '2026-01-05T17:00:00')")
        get_db().commit()
    assert sm.get("/api/overdue").json["overdue"] == []


def test_staff_login_next(app):
    from timeclock.db import get_db as gdb
    c = app.test_client()
    login(c)
    t = csrf_from(c, "/admin/employees")
    c.post("/admin/employees", data={"name": "Sue", "tag_uid": "S1", "category": "security_monitor", "csrf": t})
    c.post("/admin/employees/1", data={"action": "set_login", "username": "sue", "password": STAFF_PW, "csrf": t})
    s = app.test_client()
    tok = csrf_from(s, "/staff/login?next=/")
    r = s.post("/staff/login?next=/", data={"username": "sue", "password": STAFF_PW, "accept": "1", "csrf": tok})
    assert r.headers["Location"] == "/"
    s2 = app.test_client()
    tok = csrf_from(s2, "/staff/login")
    r = s2.post("/staff/login?next=//evil.example", data={"username": "sue", "password": STAFF_PW, "accept": "1",
                                                          "csrf": tok})
    assert r.headers["Location"] == "/staff"


def test_mobile_support(client):
    # every page carries the menu button, the phone script and the home-screen manifest
    login(client)
    html = client.get("/admin").get_data(as_text=True)
    assert 'class="menu-toggle"' in html and "app.js" in html and 'rel="manifest"' in html
    assert 'name="viewport"' in html
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.mimetype == "application/manifest+json"
    data = m.json
    assert data["display"] == "standalone" and data["start_url"] == "/staff"
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert client.get("/static/icon-180.png").status_code == 200


def test_multi_site(client, app):
    token = login(client)
    # a second site next to the default "Main Site"
    client.post("/admin/locations", data={"name": "Downtown", "code": "Downtown", "csrf": token})
    with app.app_context():
        assert [r["code"] for r in get_db().execute("SELECT code FROM locations ORDER BY id")] == ["main", "downtown"]
    assert "already used" in client.post("/admin/locations", data={"name": "X", "code": "downtown", "csrf": token},
                                         follow_redirects=True).get_data(as_text=True)
    people = [("Sue", "S1", "security_monitor", 1), ("Dee", "D1", "security_monitor", 2),
              ("Ivy", "I1", "in_house_resident", 1), ("Rex", "R1", "in_house_resident", 2)]
    for name, uid, cat, site in people:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat,
                                              "location_id": site, "csrf": token})
    for emp_id, user in [(1, "sue"), (2, "dee")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})

    # kiosk: a chooser at "/", one link per site; scans record the kiosk's site
    anon = app.test_client()
    html = anon.get("/").get_data(as_text=True)
    assert "/kiosk/main" in html and "/kiosk/downtown" in html
    assert "Downtown" in anon.get("/kiosk/downtown").get_data(as_text=True)
    assert anon.get("/kiosk/nowhere").status_code == 404
    assert anon.post("/api/scan", json={"uid": "R1", "site": "downtown"}).json["site"] == "Downtown"
    anon.post("/api/scan", json={"uid": "I1", "site": "main"})
    anon.post("/api/scan", json={"uid": "S1", "site": "downtown"})      # Sue visits Downtown
    with app.app_context():
        assert [r[0] for r in get_db().execute("SELECT location_id FROM punches ORDER BY id")] == [2, 1, 2]
    assert sorted(p["name"] for p in client.get("/api/present?site=downtown").json) == ["Rex", "Sue"]
    assert [p["name"] for p in client.get("/api/present?site=main").json] == ["Ivy"]

    sue, _ = staff_login(app, "sue", STAFF_PW)
    dee, _ = staff_login(app, "dee", STAFF_PW)
    st_sue, st_dee = csrf_from(sue, "/staff"), csrf_from(dee, "/staff")
    # signed-in staff see who's onsite at their own site only
    assert sue.get("/api/present?site=main").status_code == 200
    assert sue.get("/api/present?site=downtown").status_code == 403

    # Staff Log: each sees only their own site's people (Sue's own scan still shows at her site)
    html = sue.get("/staff").get_data(as_text=True)
    assert "<td>Ivy</td>" in html and "<td>Rex</td>" not in html and "<td>Sue</td>" in html
    html = dee.get("/staff").get_data(as_text=True)
    assert "<td>Rex</td>" in html and "<td>Ivy</td>" not in html
    assert dee.post("/punches/2/tests", data={"ba": "POS", "csrf": st_dee}).status_code == 404   # Ivy's scan

    # Secondary Log: can't log against another site's resident
    dee.post("/secondary", data={"employee_id": 3, "kind": "pat_down", "date": "2026-11-20", "time": "10:00",
                                 "csrf": st_dee})
    dee.post("/secondary", data={"employee_id": 4, "kind": "pat_down", "date": "2026-11-20", "time": "10:00",
                                 "result": "CLEAR", "csrf": st_dee})
    with app.app_context():
        assert [r[0] for r in get_db().execute("SELECT employee_id FROM secondary_log")] == [4]
    assert sue.post("/secondary/1/result", data={"result": "FOUND", "csrf": st_sue}).status_code == 404

    # Log Book and incident reports carry the writer's site
    today = datetime.now().strftime("%Y-%m-%d")
    sue.post("/logbook", data={"kind": "onsite", "onsite_type": "Visitor", "date": today, "time": "00:01",
                               "details": "Main site visitor", "csrf": st_sue})
    with app.app_context():
        assert get_db().execute("SELECT location_id FROM logbook").fetchone()[0] == 1
    assert "Main site visitor" in sue.get("/logbook").get_data(as_text=True)
    assert "Main site visitor" not in dee.get("/logbook").get_data(as_text=True)
    assert dee.post("/logbook/1/result", data={"result": "VERIFIED", "csrf": st_dee}).status_code == 404
    sue.post("/logbook/incidents/new", data={"date": today, "time": "00:02", "location": "Lobby",
                                             "type": "Other", "severity": "LOW", "description": "Spill",
                                             "people": "3", "csrf": st_sue})
    assert sue.get("/logbook/incidents/1").status_code == 200
    assert dee.get("/logbook/incidents/1").status_code == 404
    assert "Lobby" not in dee.get("/logbook/incidents").get_data(as_text=True)
    # Dee can't name another site's resident in a report
    r = dee.post("/logbook/incidents/new", data={"date": today, "time": "00:03", "location": "Gate",
                                                 "type": "Other", "severity": "LOW", "description": "x",
                                                 "people": "3", "csrf": st_dee})
    assert "Only In House and Home Detention Residents" in r.get_data(as_text=True)

    # Movement plans and the ETA Log follow the resident's site
    client.post("/movement/new", data=plan_form(employee_id=4, plan_date="2026-01-05", csrf=token))
    assert sue.get("/movement/1").status_code == 404 and dee.get("/movement/1").status_code == 200
    with app.app_context():
        get_db().execute("DELETE FROM punches WHERE employee_id = 4")          # forget today's scan
        get_db().execute("INSERT INTO punches (employee_id, direction, ts) VALUES (4, 'OUT', '2026-01-05T08:00:00')")
        get_db().commit()
    assert [o["name"] for o in dee.get("/api/overdue").json["overdue"]] == ["Rex"]
    assert sue.get("/api/overdue").json["overdue"] == []
    assert "Rex" not in sue.get("/eta").get_data(as_text=True)
    with app.app_context():
        eta_id = get_db().execute("SELECT id FROM eta_log").fetchone()[0]
    assert sue.post(f"/eta/{eta_id}/verify", data={"verified": "1", "csrf": st_sue}).status_code == 404
    # a monitor's badge scan lists overdue residents at the kiosk's site
    assert [o["name"] for o in anon.post("/api/scan", json={"uid": "D1", "site": "downtown"}).json["overdue"]] == ["Rex"]

    # admin: all sites by default, or one site with the switcher
    html = client.get("/admin").get_data(as_text=True)
    assert "/kiosk/downtown" in html and "View Site" in html
    client.post("/admin/site", data={"site_id": 2, "next": "/admin/employees", "csrf": token})
    html = client.get("/admin/residents").get_data(as_text=True)
    assert "<td>Rex</td>" in html and "<td>Ivy</td>" not in html and "Residents · Downtown" in html
    client.post("/admin/site", data={"site_id": "", "csrf": token})
    html = client.get("/admin/residents").get_data(as_text=True)
    assert "<td>Rex</td>" in html and "<td>Ivy</td>" in html
    csv_text = client.get("/admin/export.csv?start=2000-01-01&end=2100-01-01").get_data(as_text=True)
    assert "Home Site,Scanned At Site" in csv_text and "Sue,Security Monitors,S1,Onsite" in csv_text
    assert ",Main Site,Downtown" in csv_text                            # Sue scanned in at Downtown

    # a site with people can't be deleted; moving them frees it up
    r = client.post("/admin/locations/2", data={"action": "delete", "csrf": token}, follow_redirects=True)
    assert "Move everyone" in r.get_data(as_text=True)
    # deactivating a site takes its kiosk offline
    client.post("/admin/locations/2", data={"name": "Downtown", "code": "downtown", "csrf": token})
    assert anon.get("/kiosk/downtown").status_code == 404
    assert "Scan Badge" in anon.get("/").get_data(as_text=True)     # one active site left: "/" is its kiosk


def test_existing_data_moves_to_default_site(app):
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT name, code FROM locations").fetchall()[0][:] == ("Main Site", "main")
    add_emp(app, "Ana", "A1")                            # inserted without a site
    scan(app, "A1", T0)
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT location_id FROM employees").fetchone()[0] == 1
        assert db.execute("SELECT location_id FROM punches").fetchone()[0] == 1
    # with one site, "/" is that site's kiosk
    assert "Scan Badge" in app.test_client().get("/").get_data(as_text=True)


# ---------------------------------------------------------------- security and audit

def test_first_admin_setup_and_signin(client, app):
    token = csrf_from(client, "/admin/login")
    base = {"name": "Pat Boss", "username": "boss", "password": ADMIN_PW, "confirm": ADMIN_PW, "accept": "1",
            "csrf": token}
    for bad, msg in [({"setup_key": "nope"}, "setup key is wrong"), ({"setup_key": ""}, "setup key is wrong"),
                     ({"setup_key": "pw", "password": "short", "confirm": "short"}, "at least 12"),
                     ({"setup_key": "pw", "password": "password1234", "confirm": "password1234"}, "too common"),
                     ({"setup_key": "pw", "password": "boss-is-the-best-1", "confirm": "boss-is-the-best-1"}, "username"),
                     ({"setup_key": "pw", "accept": ""}, "tick the box")]:
        r = client.post("/admin/login", data={**base, **bad}, follow_redirects=True)
        assert msg in r.get_data(as_text=True), msg
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM admins").fetchone()[0] == 0
    login(client)                                                  # creates the account
    with app.app_context():
        assert get_db().execute("SELECT name FROM admins").fetchone()[0] == "Pat Boss"
    # the setup key is no longer a way in
    c = app.test_client()
    t = csrf_from(c, "/admin/login")
    assert "setup_key" not in c.get("/admin/login").get_data(as_text=True)
    r = c.post("/admin/login", data={"username": "admin", "password": "pw", "accept": "1", "csrf": t})
    assert r.status_code == 200 and c.get("/admin").status_code == 302
    # the system-use notice must be accepted
    r = c.post("/admin/login", data={"username": "boss", "password": ADMIN_PW, "csrf": t})
    assert "tick the box" in r.get_data(as_text=True) and c.get("/admin").status_code == 302
    assert "Privacy Act" in c.get("/admin/login").get_data(as_text=True)
    assert "Privacy Act" in c.get("/staff/login").get_data(as_text=True)


def test_second_setup_key(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "k.db"), "SECRET_KEY": "test",
                      "ADMIN_PASSWORD": "pw", "ADMIN_PASSWORD_2": "pw-two", "FORCE_PASSWORD_CHANGE": False})
    c = app.test_client()
    base = {"name": "Pat Boss", "username": "boss", "password": ADMIN_PW, "confirm": ADMIN_PW, "accept": "1",
            "csrf": csrf_from(c, "/admin/login")}
    r = c.post("/admin/login", data={**base, "setup_key": "pw-tw"}, follow_redirects=True)
    assert "setup key is wrong" in r.get_data(as_text=True)
    c.post("/admin/login", data={**base, "setup_key": "pw-two"})
    with app.app_context():
        assert get_db().execute("SELECT name FROM admins").fetchone()[0] == "Pat Boss"


def test_lockout_and_unlock(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Sue", "tag_uid": "S1", "category": "security_monitor", "csrf": token})
    client.post("/admin/employees/1", data={"action": "set_login", "username": "sue", "password": STAFF_PW, "csrf": token})
    for _ in range(5):
        _, r = staff_login(app, "sue", "wrong-password-here")
    c, r = staff_login(app, "sue", STAFF_PW)                      # right password, but locked
    assert "locked" in r.get_data(as_text=True) and c.get("/staff").status_code == 302
    assert "Locked until" in client.get("/admin/employees/1").get_data(as_text=True)
    client.post("/admin/employees/1", data={"action": "unlock", "csrf": token})
    c, r = staff_login(app, "sue", STAFF_PW)
    assert r.status_code == 302 and c.get("/staff").status_code == 200
    with app.app_context():
        actions = [r[0] for r in get_db().execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions.count("login_failed") >= 6 and "account_locked" in actions and "account_unlocked" in actions
    # admins lock out too
    a = app.test_client()
    for _ in range(5):
        t = csrf_from(a, "/admin/login")
        a.post("/admin/login", data={"username": "boss", "password": "nope-nope-nope", "accept": "1", "csrf": t})
    t = csrf_from(a, "/admin/login")
    r = a.post("/admin/login", data={"username": "boss", "password": ADMIN_PW, "accept": "1", "csrf": t})
    assert "locked" in r.get_data(as_text=True)


def test_session_timeouts(client, app):
    login(client)
    assert client.get("/admin").status_code == 200
    with client.session_transaction() as s:
        s["last_seen"] -= 16 * 60                                  # 16 minutes idle
    r = client.get("/admin")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    login(client)
    with client.session_transaction() as s:
        s["auth_at"] -= 13 * 3600                                  # past the 12-hour maximum
    assert client.get("/admin").status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action = 'session_timeout'").fetchone()[0] == 2


def test_forced_password_change(client, app):
    app.config["FORCE_PASSWORD_CHANGE"] = True
    token = login(client)
    client.post("/admin/employees", data={"name": "Sue Park", "tag_uid": "S1", "category": "security_monitor",
                                          "csrf": token})
    client.post("/admin/employees/1", data={"action": "set_login", "username": "sue", "password": STAFF_PW,
                                            "csrf": token})
    c, r = staff_login(app, "sue", STAFF_PW)
    assert r.headers["Location"].endswith("/account/password")
    assert c.get("/staff").headers["Location"].endswith("/account/password")    # can't go anywhere else
    t = csrf_from(c, "/account/password")
    r = c.post("/account/password", data={"current": STAFF_PW, "password": "sue-park-secret-1",
                                          "confirm": "sue-park-secret-1", "csrf": t})
    assert "include your name" in r.get_data(as_text=True)
    new = "Granite-orchid-sunrise-9"
    c.post("/account/password", data={"current": STAFF_PW, "password": new, "confirm": new, "csrf": t})
    assert c.get("/staff").status_code == 200
    c2, r = staff_login(app, "sue", new)
    assert r.headers["Location"] == "/staff"


def test_admin_accounts(client, app):
    token = login(client)
    client.post("/admin/users", data={"name": "Lee Chan", "username": "lee", "password": "Copper-willow-bridge-3",
                                      "csrf": token})
    html = client.get("/admin/users").get_data(as_text=True)
    assert "Lee Chan" in html and "Must change password" in html
    # can't deactivate yourself
    client.post("/admin/users/1", data={"action": "deactivate", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT active FROM admins WHERE id = 1").fetchone()[0] == 1
    # Lee signs in; once deactivated, Lee's open session ends at the next request
    lee = app.test_client()
    login(lee, "lee", "Copper-willow-bridge-3")
    assert lee.get("/admin").status_code == 200
    client.post("/admin/users/2", data={"action": "deactivate", "csrf": token})
    assert lee.get("/admin").status_code == 302
    # actions are signed with the admin's own name
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "csrf": token})
    with app.app_context():
        row = get_db().execute("SELECT actor_name, actor_type FROM audit_log WHERE action = 'employee_created'").fetchone()
    assert row[:] == ("Pat Boss", "admin")


def test_audit_log_is_append_only_and_verifiable(client, app):
    import sqlite3
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "csrf": token})
    client.get("/admin/export.csv")
    html = client.get("/admin/audit").get_data(as_text=True)
    assert "Person added" in html and "Data exported" in html and "Signed in" in html
    client.post("/admin/audit/verify", data={"csrf": token})
    assert "Integrity verified" in client.get("/admin/audit").get_data(as_text=True)
    with app.app_context():
        db = get_db()
        for sql in ("UPDATE audit_log SET actor_name = 'x'", "DELETE FROM audit_log"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
        db.rollback()
        # someone with the database file drops the guard and edits a row: the chain shows it
        db.execute("DROP TRIGGER audit_log_no_update")
        db.execute("UPDATE audit_log SET actor_name = 'Someone else' WHERE id = 2")
        db.commit()
    client.post("/admin/audit/verify", data={"csrf": token})
    assert "Integrity check FAILED at entry #2" in client.get("/admin/audit").get_data(as_text=True)
    assert client.get("/admin/audit.csv").data.startswith(b"id,at,actor_type")


def test_void_not_delete(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "csrf": token})
    client.post("/admin/employees", data={"name": "Oops", "tag_uid": "X9", "category": "administrative", "csrf": token})
    client.post("/api/scan", json={"uid": "I1"})
    assert [p["name"] for p in client.get("/api/present").json] == ["Ivy"]
    assert client.post("/admin/punches/1/delete", data={"csrf": token}).status_code == 404
    client.post("/admin/punches/1/void", data={"reason": "", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT voided_at FROM punches").fetchone()[0] is None
    client.post("/admin/punches/1/void", data={"reason": "Test scan", "csrf": token})
    assert client.get("/api/present").json == []                    # no longer counts
    html = client.get("/admin/logs").get_data(as_text=True)
    assert "VOID · Pat Boss" in html and "Test scan" in html       # but stays on record
    assert ",Test scan" in client.get("/admin/export.csv").get_data(as_text=True)
    # a person with records can't be deleted; one added by mistake can
    r = client.post("/admin/employees/1", data={"action": "delete", "csrf": token}, follow_redirects=True)
    assert "be deleted. Untick Active" in r.get_data(as_text=True)
    client.post("/admin/employees/2", data={"action": "delete", "csrf": token})
    with app.app_context():
        assert [r[0] for r in get_db().execute("SELECT name FROM employees")] == ["Ivy"]


def test_security_headers(client, app):
    r = client.get("/admin/login")
    for h in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy"):
        assert h in r.headers
    assert r.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]


# ---------------------------------------------------------------- resident accountability

def _acct_setup(client, app, count_times):
    """Admin, two In House Residents, one Home Detention Resident and a Security Monitor with a login."""
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Rex", "R1", "in_house_resident"),
                           ("Hal", "H1", "home_detention_resident"), ("Sue", "S1", "security_monitor"),
                           ("Cal", "C1", "administrative")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(4, "sue"), (5, "cal")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    r = client.post("/admin/locations/1", data={"name": "Main Site", "code": "main", "active": "on",
                                                "count_times": count_times, "csrf": token})
    assert r.status_code == 302, r.get_data(as_text=True)
    return token


def test_headcount_and_unaccounted_case(client, app):
    from timeclock.db import now
    hm = now().strftime("%H:%M")
    token = _acct_setup(client, app, f"{hm}")
    client.post("/api/scan", json={"uid": "I1"})                        # Ivy onsite
    client.post("/api/scan", json={"uid": "R1"})
    with app.app_context():                                             # Rex offsite (a later scan)
        get_db().execute("UPDATE punches SET ts = strftime('%Y-%m-%dT%H:%M:%S', ts, '-1 minute') WHERE employee_id = 2")
        get_db().commit()
    client.post("/api/scan", json={"uid": "R1"})

    sue, _ = staff_login(app, "sue", STAFF_PW)
    html = sue.get("/accountability").get_data(as_text=True)
    assert "Due now" in html and "Count Due: " + hm in html            # schedule + alert bar
    html = sue.get("/accountability/count?site=1").get_data(as_text=True)
    assert "Ivy" in html and "Rex" in html and "Hal" not in html        # In House Residents only
    assert "Scheduled count " + hm in html
    st = csrf_from(sue, "/accountability")
    started = re.search(r'name="started_at" value="([^"]+)"', html).group(1)

    # every resident must be marked
    html = sue.post("/accountability/count", data={"site_id": 1, "started_at": started, "s_1": "PRESENT",
                                                   "csrf": st}).get_data(as_text=True)
    assert "Not marked: Rex" in html
    r = sue.post("/accountability/count", data={"site_id": 1, "started_at": started, "s_1": "PRESENT",
                                                "s_2": "UNACCOUNTED", "n_2": "Not in room", "csrf": st})
    assert r.status_code == 302
    with app.app_context():
        db = get_db()
        c = db.execute("SELECT * FROM counts").fetchone()
        assert c["kind"] == "scheduled" and c["scheduled_for"][11:16] == hm
        assert (c["total"], c["present"], c["unaccounted"]) == (2, 1, 1)
        case = db.execute("SELECT * FROM unaccounted").fetchone()
        assert case["employee_id"] == 2 and case["source"] == "count" and case["status"] == "OPEN"
        inc = db.execute("SELECT * FROM incidents WHERE id = ?", (case["incident_id"],)).fetchone()
        assert inc["type"] == "Absconding / unaccounted for" and inc["severity"] == "HIGH"
        assert db.execute("SELECT COUNT(*) FROM logbook WHERE incident_id = ?", (inc["id"],)).fetchone()[0] == 1
        assert "Count note: Not in room" in case["last_seen"]
    html = sue.get(r.headers["Location"]).get_data(as_text=True)
    assert "Unaccounted: Rex (Case #1)" in html                          # alert bar
    assert "Due now" not in sue.get("/accountability").get_data(as_text=True)

    # steps: a note is required; each step goes on the incident report
    assert "Add a note" in sue.post("/accountability/cases/1/step", data={
        "step": "search", "date": now().strftime("%Y-%m-%d"), "time": hm, "note": "", "csrf": st},
        follow_redirects=True).get_data(as_text=True)
    sue.post("/accountability/cases/1/step", data={"step": "search", "date": now().strftime("%Y-%m-%d"),
                                                    "time": hm, "note": "Dorms and yard, not found", "csrf": st})
    sue.post("/accountability/cases/1/step", data={"step": "rrm", "date": now().strftime("%Y-%m-%d"),
                                                    "time": hm, "note": "RRM duty officer J. Smith", "csrf": st})
    html = sue.get("/accountability/cases/1").get_data(as_text=True)
    assert "Dorms and yard, not found" in html and "RRM duty officer J. Smith" in html
    with app.app_context():
        addenda = [r[0] for r in get_db().execute("SELECT text FROM incident_addenda ORDER BY id")]
        assert len(addenda) == 2 and addenda[0].startswith("[Unaccounted case #1] Searched the building")

    # escape, then closed with an outcome
    sue.post("/accountability/cases/1/status", data={"action": "escape", "notes": "Reported to RRM 22:40",
                                                      "csrf": st})
    assert "Escape: Rex" in sue.get("/accountability").get_data(as_text=True)
    assert "Pick the outcome" in sue.post("/accountability/cases/1/status", data={
        "action": "close", "notes": "x", "csrf": st}, follow_redirects=True).get_data(as_text=True)
    sue.post("/accountability/cases/1/status", data={"action": "close", "outcome": "Taken into custody",
                                                      "notes": "Arrested by USMS", "csrf": st})
    with app.app_context():
        case = get_db().execute("SELECT * FROM unaccounted").fetchone()
        assert case["status"] == "CLOSED" and case["escape_declared_at"] and case["outcome"] == "Taken into custody"
        actions = {r[0] for r in get_db().execute("SELECT action FROM audit_log")}
        assert {"count_completed", "case_opened", "case_step", "case_escape", "case_closed"} <= actions
    assert "Unaccounted: Rex" not in sue.get("/accountability").get_data(as_text=True)
    assert "is closed" in sue.post("/accountability/cases/1/step", data={
        "step": "police", "date": now().strftime("%Y-%m-%d"), "time": hm, "note": "x", "csrf": st},
        follow_redirects=True).get_data(as_text=True)

    # a second count for the same slot is an extra count
    sue.post("/accountability/count", data={"site_id": 1, "s_1": "PRESENT", "s_2": "OUT", "csrf": st})
    with app.app_context():
        c = get_db().execute("SELECT * FROM counts WHERE id = 2").fetchone()
        assert c["kind"] == "unscheduled" and c["scheduled_for"] is None
    html = sue.get("/accountability/counts/2").get_data(as_text=True)
    assert "Differences from the scans" not in html                    # Rex out and scanned Offsite

    # people with counts or cases can't be deleted
    client.post("/admin/employees/2", data={"action": "delete", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM employees WHERE id = 2").fetchone()[0] == 1

    # another site's staff can't see this site's cases or counts
    client.post("/admin/locations", data={"name": "Downtown", "code": "downtown", "csrf": token})
    client.post("/admin/employees", data={"name": "Dee", "tag_uid": "D1", "category": "security_monitor",
                                          "location_id": 2, "csrf": token})
    client.post("/admin/employees/6", data={"action": "set_login", "username": "dee", "password": STAFF_PW,
                                           "csrf": token})
    dee, _ = staff_login(app, "dee", STAFF_PW)
    assert dee.get("/accountability/cases/1").status_code == 404
    assert dee.get("/accountability/counts/1").status_code == 404
    assert dee.get("/accountability/count?site=1").get_data(as_text=True).count("Ivy") == 0


def test_count_times_validation_and_missed_alert(client, app):
    from timeclock.db import fmt, now
    slot = (now() - timedelta(hours=2)).replace(second=0, microsecond=0)
    token = _acct_setup(client, app, slot.strftime("%H:%M"))
    assert "must be 24-hour HH:MM" in client.post("/admin/locations/1", data={
        "name": "Main Site", "code": "main", "active": "on", "count_times": "8am", "csrf": token},
        follow_redirects=True).get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT count_times FROM locations WHERE id = 1").fetchone()[0] == slot.strftime("%H:%M")
        # counts were already being done before this slot, so it counts as missed
        earlier = fmt(slot - timedelta(hours=1))
        get_db().execute("""INSERT INTO counts (location_id, kind, started_at, completed_at, by_name, total, present,
                            out_ok, unaccounted) VALUES (1, 'unscheduled', ?, ?, 'Sue', 2, 2, 0, 0)""", (earlier, earlier))
        get_db().commit()
    assert "Missed Count" in client.get("/admin").get_data(as_text=True)
    html = client.get(f"/reports/daily?date={slot:%Y-%m-%d}").get_data(as_text=True)
    assert "MISSED" in html
    # a count done since then clears the alert (the report still shows the miss)
    st = csrf_from(client, "/accountability")
    client.post("/accountability/count", data={"site_id": 1, "s_1": "PRESENT", "s_2": "PRESENT", "csrf": st})
    assert "Missed Count" not in client.get("/admin").get_data(as_text=True)
    assert "MISSED" in client.get(f"/reports/daily?date={slot:%Y-%m-%d}").get_data(as_text=True)


def test_case_from_overdue_eta(client, app):
    token = _acct_setup(client, app, "")
    client.post("/api/scan", json={"uid": "R1"})
    with app.app_context():
        get_db().execute("UPDATE punches SET ts = strftime('%Y-%m-%dT%H:%M:%S', ts, '-1 hour')")
        get_db().commit()
    client.post("/api/scan", json={"uid": "R1"})                        # Rex leaves
    assert client.get("/eta").status_code == 200                        # opens the ETA entry
    with app.app_context():
        get_db().execute("UPDATE eta_log SET eta = '2000-01-01T00:00:00'")
        get_db().commit()
    html = client.get("/eta").get_data(as_text=True)
    assert "/accountability/cases/new?eta=1" in html                     # "Report unaccounted" button
    html = client.get("/accountability/cases/new?eta=1").get_data(as_text=True)
    assert "Scanned Offsite" in html
    from timeclock.db import now
    data = {"employee_id": 2, "eta_id": 1, "date": now().strftime("%Y-%m-%d"), "time": now().strftime("%H:%M"),
            "last_seen": "Left for work", "csrf": token}
    r = client.post("/accountability/cases/new", data=data)
    assert r.headers["Location"].endswith("/accountability/cases/1")
    with app.app_context():
        case = get_db().execute("SELECT * FROM unaccounted").fetchone()
        assert case["source"] == "eta" and case["eta_id"] == 1
    # only one open case per resident
    assert client.post("/accountability/cases/new", data=data).headers["Location"].endswith("/accountability/cases/1")
    # residents only, and not in the future
    assert "Pick the resident" in client.post("/accountability/cases/new", data={
        **data, "employee_id": 4}).get_data(as_text=True)


def test_reports(client, app):
    token = _acct_setup(client, app, "")
    day = T0.strftime("%Y-%m-%d")
    scan(app, "R1", T0)                                                 # Rex in
    scan(app, "R1", T0 + timedelta(hours=1))                            # out at 09:00
    scan(app, "R1", T0 + timedelta(hours=6))                            # back at 14:00
    scan(app, "I1", T0)
    with app.app_context():
        from timeclock import eta
        eta.sync()
        get_db().execute("UPDATE eta_log SET eta = ?", (f"{day}T11:00:00",))   # due back 11:00: 180 min late
        get_db().execute("UPDATE punches SET ba_result = 'POS' WHERE employee_id = 1")
        get_db().commit()

    html = client.get("/reports").get_data(as_text=True)
    assert "Daily Accountability Report" in html and "Resident Summary" in html
    html = client.get(f"/reports/daily?date={day}").get_data(as_text=True)
    assert "Rex" in html and "180 min" in html and "No approved plan" in html and "Positive" in html
    html = client.get(f"/reports/residents?start={day}&end={day}").get_data(as_text=True)
    assert "Minutes late (total)" in html
    csv_text = client.get(f"/reports/residents?start={day}&end={day}&format=csv").get_data(as_text=True)
    lines = csv_text.splitlines()
    assert lines[0].startswith("Resident,Category,Site,Active,Departures")
    rex = next(l for l in lines if l.startswith("Rex,"))
    assert rex.split(",")[4:8] == ["1", "1", "1", "180"]               # departures, no plan, late, minutes
    ivy = next(l for l in lines if l.startswith("Ivy,"))
    assert ivy.split(",")[4 + 8] == "1"                                 # BA positive
    html = client.get(f"/reports/residents/2?start={day}&end={day}").get_data(as_text=True)
    assert "Resident Activity Report" in html and "Late" in html
    assert client.get("/reports/residents/4").status_code == 404        # staff, not a resident

    # Case Managers can see reports; Security Monitors can't
    cal, _ = staff_login(app, "cal", STAFF_PW)
    assert cal.get("/reports").status_code == 200
    sue, _ = staff_login(app, "sue", STAFF_PW)
    assert sue.get("/reports").status_code == 403
    assert "Reports</a>" not in sue.get("/staff").get_data(as_text=True)
    with app.app_context():
        actions = [r[0] for r in get_db().execute("SELECT action FROM audit_log")]
        assert "report_viewed" in actions and "export" in actions


# ---------------------------------------------------------------- medications

def med_form(**kw):
    data = {"name": "Sertraline", "strength": "50 mg", "dose": "1 tablet", "route": "Oral",
            "frequency": "Once daily", "times": "08:00", "start_date": "2026-12-01", "storage": "staff",
            "prescriber": "Dr. Lee", "change_reason": "Prescription from Dr. Lee"}
    data.update(kw)
    return data


def test_medications_are_versioned_and_audited(client, app):
    import json
    token = _acct_setup(client, app, "")                                # Ivy=1, Rex=2, Hal=3, Sue=4 (monitor), Cal=5 (CM)
    # add: validation, then a good entry
    html = client.post("/medications/resident/1", data={**med_form(name="", times="8am", change_reason=""),
                                                        "csrf": token}).get_data(as_text=True)
    assert "Enter the medication name" in html and "Times must be 24-hour" in html and "Give the source" in html
    r = client.post("/medications/resident/1", data={**med_form(controlled="on"), "csrf": token})
    assert r.status_code == 302
    assert client.post("/medications/resident/4", data={**med_form(), "csrf": token}).status_code == 404  # staff

    # change: needs a reason, bumps the version, keeps before/after
    assert "Give a reason" in client.post("/medications/1", data={**med_form(dose="2 tablets", change_reason=""),
                                                                  "csrf": token}).get_data(as_text=True)
    client.post("/medications/1", data={**med_form(dose="2 tablets", controlled="on",
                                                   change_reason="Dose increased per Dr. Lee"), "csrf": token})
    client.post("/medications/1/discontinue", data={"reason": "Stopped by Dr. Lee", "csrf": token})
    # a discontinued medication can't be changed
    client.post("/medications/1", data={**med_form(dose="3 tablets"), "csrf": token})
    client.post("/medications/resident/1/profile", data={"allergies": "Penicillin (rash)", "notes": "",
                                                         "change_reason": "Reported at intake", "csrf": token})
    with app.app_context():
        db = get_db()
        med = db.execute("SELECT * FROM medications WHERE id = 1").fetchone()
        assert (med["status"], med["version"], med["dose"]) == ("DISCONTINUED", 3, "2 tablets")
        hist = db.execute("SELECT * FROM medication_history WHERE medication_id = 1 ORDER BY version").fetchall()
        assert [h["action"] for h in hist] == ["added", "changed", "discontinued"]
        assert json.loads(hist[1]["changes"]) == {"dose": ["1 tablet", "2 tablets"]}
        assert json.loads(hist[0]["snapshot"])["dose"] == "1 tablet"         # earlier version kept exactly
        assert hist[1]["reason"] == "Dose increased per Dr. Lee" and hist[1]["by_name"] == "Pat Boss"
        # nothing can be deleted, and the history can't be rewritten
        for sql in ("DELETE FROM medications WHERE id = 1", "DELETE FROM medication_history",
                    "UPDATE medication_history SET reason = 'x'", "DELETE FROM medication_profiles"):
            with pytest.raises(Exception):
                db.execute(sql)
        db.rollback()
        actions = [r[0] for r in db.execute("SELECT action FROM audit_log")]
        assert {"med_added", "med_changed", "med_discontinued", "med_profile_changed"} <= set(actions)

    html = client.get("/medications/resident/1").get_data(as_text=True)
    assert "Penicillin (rash)" in html and "Discontinued (1)" in html and "Stopped by Dr. Lee" in html
    assert "<del>1 tablet</del>" in html
    html = client.get("/medications/1").get_data(as_text=True)
    assert "Version 3" in html and "Version 1" in html
    assert "Penicillin" in client.get("/medications").get_data(as_text=True)
    csv_text = client.get("/medications.csv").get_data(as_text=True)
    assert "Sertraline" in csv_text and "Penicillin (rash)" in csv_text and "Stopped by Dr. Lee" in csv_text

    # viewing is logged
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action = 'med_viewed'").fetchone()[0] >= 2

    # Security Monitors can view but not change; Case Managers can change
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/medications")
    assert "Penicillin" in sue.get("/medications/resident/1").get_data(as_text=True)
    assert "Add medication" not in sue.get("/medications/resident/1").get_data(as_text=True)
    assert sue.post("/medications/resident/1", data={**med_form(), "csrf": st}).status_code == 403
    assert sue.get("/medications.csv").status_code == 403
    cal, _ = staff_login(app, "cal", STAFF_PW)
    sc = csrf_from(cal, "/medications")
    assert cal.post("/medications/resident/2", data={**med_form(name="Metformin"), "csrf": sc}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT created_by FROM medications WHERE id = 2").fetchone()[0] == "Cal"
    # a resident with medication records can't be deleted
    client.post("/admin/employees/2", data={"action": "delete", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM employees WHERE id = 2").fetchone()[0] == 1

    # other sites can't see them
    client.post("/admin/locations", data={"name": "Downtown", "code": "downtown", "csrf": token})
    client.post("/admin/employees", data={"name": "Dee", "tag_uid": "D1", "category": "security_monitor",
                                          "location_id": 2, "csrf": token})
    client.post("/admin/employees/6", data={"action": "set_login", "username": "dee", "password": STAFF_PW,
                                           "csrf": token})
    dee, _ = staff_login(app, "dee", STAFF_PW)
    assert dee.get("/medications/resident/1").status_code == 404
    assert dee.get("/medications/1").status_code == 404
    assert "Ivy" not in dee.get("/medications").get_data(as_text=True)


# ---------------------------------------------------------------- medication administration log

def test_medication_administration_log(client, app):
    from timeclock.db import fmt, now
    token = _acct_setup(client, app, "")                                # Ivy=1, Rex=2, Sue=4 (monitor)
    current = now()
    hm = current.strftime("%H:%M")
    early = (current - timedelta(hours=3)).replace(second=0)
    client.post("/medications/resident/1", data={**med_form(times=f"{hm}, {early:%H:%M}"), "csrf": token})
    client.post("/medications/resident/1", data={**med_form(name="Ibuprofen", times="", frequency="As needed (PRN)"),
                                                 "csrf": token})
    with app.app_context():                                              # the list was set up yesterday
        get_db().execute("UPDATE medications SET created_at = ?", (fmt(current - timedelta(days=1)),))
        get_db().commit()

    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/medications/log")
    # The Med Log is part of Medications: a tab and a summary there, no menu item; old links still work.
    main = sue.get("/medications").get_data(as_text=True)
    assert "Med Log · Today" in main and main.count(">Med Log</a>") == 1
    assert '<span>1</span>due now' in main and '<span>1</span>overdue' in main
    r = sue.get("/mar/record/1?slot=x")
    assert r.status_code == 308 and r.headers["Location"].endswith("/medications/log/record/1?slot=x")
    assert sue.post("/mar/record/1", data={"csrf": st}).status_code == 308
    html = sue.get("/medications/log").get_data(as_text=True)
    assert "Medication Doses Overdue: 1" in html                        # the dose 3 hours ago
    slot = f"{current:%Y-%m-%d}T{hm}:00"
    assert f"slot={slot}" in html.replace("%3A", ":") and "Due now" in html

    # record the due dose: validation, then taken
    url = f"/medications/log/record/1?slot={slot}"
    page = sue.get(url).get_data(as_text=True)
    assert "Sertraline" in page and "Ivy" in page
    html = sue.post(url, data={"status": "REFUSED", "date": current.strftime("%Y-%m-%d"), "time": hm,
                               "dose": "1 tablet", "note": "", "csrf": st}).get_data(as_text=True)
    assert "Add a note saying why" in html
    r = sue.post(url, data={"status": "TAKEN", "date": current.strftime("%Y-%m-%d"), "time": hm, "dose": "1 tablet",
                            "csrf": st})
    assert r.status_code == 302
    # can't record the same dose twice
    assert "already been recorded" in sue.get(url, follow_redirects=True).get_data(as_text=True)
    # the overdue dose: refused, with a reason; the alert clears
    url2 = f"/medications/log/record/1?slot={early:%Y-%m-%dT%H:%M}:00"
    sue.post(url2, data={"status": "REFUSED", "date": f"{early:%Y-%m-%d}", "time": f"{early:%H:%M}", "dose": "1 tablet",
                         "note": "Said it upsets his stomach", "csrf": st})
    assert "Medication doses overdue" not in sue.get("/medications/log").get_data(as_text=True)
    # PRN needs a reason; future times are refused
    assert "Add the reason" in sue.post("/medications/log/record/2", data={
        "status": "TAKEN", "date": current.strftime("%Y-%m-%d"), "time": hm, "dose": "1 tablet", "csrf": st},
        follow_redirects=True).get_data(as_text=True)
    later = current + timedelta(hours=2)
    if later.date() == current.date():
        assert "in the future" in sue.post("/medications/log/record/2", data={
            "status": "TAKEN", "date": current.strftime("%Y-%m-%d"), "time": later.strftime("%H:%M"),
            "dose": "1 tablet", "note": "Headache", "csrf": st}).get_data(as_text=True)
    sue.post("/medications/log/record/2", data={"status": "TAKEN", "date": current.strftime("%Y-%m-%d"), "time": hm,
                                    "dose": "2 tablets", "note": "Headache", "csrf": st})

    # void with a reason; the slot opens again; records can't be edited or deleted
    assert "Give the reason" in sue.post("/medications/log/1/void", data={"reason": "", "csrf": st},
                                         follow_redirects=True).get_data(as_text=True)
    sue.post("/medications/log/1/void", data={"reason": "Wrong resident", "csrf": st})
    assert sue.get(url).status_code == 200
    with app.app_context():
        db = get_db()
        rows = db.execute("SELECT * FROM med_admin ORDER BY id").fetchall()
        assert [(r["status"], bool(r["voided_at"])) for r in rows] == [("TAKEN", True), ("REFUSED", False),
                                                                        ("TAKEN", False)]
        assert rows[0]["by_name"] == "Sue" and rows[0]["void_reason"] == "Wrong resident"
        assert rows[2]["scheduled_for"] is None
        for sql in ("DELETE FROM med_admin", "UPDATE med_admin SET status = 'TAKEN' WHERE id = 2",
                    "UPDATE med_admin SET void_reason = 'x' WHERE id = 1",
                    "UPDATE med_admin SET voided_at = 'x', note = 'changed' WHERE id = 2"):
            with pytest.raises(Exception):
                db.execute(sql)
        db.rollback()
        actions = [r[0] for r in db.execute("SELECT action FROM audit_log")]
        assert actions.count("mar_recorded") == 3 and "mar_voided" in actions

    # resident record: summary and every entry, including the voided one
    html = client.get("/medications/log/resident/1").get_data(as_text=True)
    assert "Medication Administration Record" in html and "Wrong resident" in html
    assert "Said it upsets his stomach" in html and "Headache" in html

    # another site can't see or record
    client.post("/admin/locations", data={"name": "Downtown", "code": "downtown", "csrf": token})
    client.post("/admin/employees", data={"name": "Dee", "tag_uid": "D1", "category": "security_monitor",
                                          "location_id": 2, "csrf": token})
    client.post("/admin/employees/6", data={"action": "set_login", "username": "dee", "password": STAFF_PW,
                                           "csrf": token})
    dee, _ = staff_login(app, "dee", STAFF_PW)
    assert dee.get(url).status_code == 404 and dee.get("/medications/log/resident/1").status_code == 404
    assert "Ivy" not in dee.get("/medications/log").get_data(as_text=True)


def test_controlled_substance_counts(client, app):
    token = _acct_setup(client, app, "")
    client.post("/medications/resident/1", data={**med_form(name="Buprenorphine", dose="2 films", times="",
                                                            frequency="As needed (PRN)", controlled="on"),
                                                 "csrf": token})
    client.post("/medications/resident/1", data={**med_form(name="Plain", times=""), "csrf": token})  # not controlled
    html = client.get("/medications/log/counts").get_data(as_text=True)
    assert "Buprenorphine" in html and "No count yet" in html and "Plain 50 mg" not in html
    # a witness is required, and must be someone else
    assert "must witness" in client.post("/medications/log/counts/1", data={"counted": "30", "witness": "", "csrf": token},
                                         follow_redirects=True).get_data(as_text=True)
    assert "someone other than you" in client.post("/medications/log/counts/1", data={
        "counted": "30", "witness": "pat boss", "csrf": token}, follow_redirects=True).get_data(as_text=True)
    from timeclock.db import fmt, now
    current = now()
    with app.app_context():                                             # starting count an hour ago
        get_db().execute("""INSERT INTO med_counts (medication_id, employee_id, location_id, counted_at, counted,
                            by_name, witness, recorded_at) VALUES (1, 1, 1, ?, 30, 'Cal', 'Sue', ?)""",
                         (fmt(current - timedelta(hours=1)), fmt(current - timedelta(hours=1))))
        get_db().commit()
    client.post("/medications/log/record/1", data={"status": "TAKEN", "date": current.strftime("%Y-%m-%d"),
                                       "time": current.strftime("%H:%M"), "dose": "2 films", "note": "Cravings",
                                       "csrf": token})
    assert "Expected now: 28" in client.get("/medications/log/counts").get_data(as_text=True)
    # a mismatch needs a note and is flagged
    assert "doesn&#39;t match the expected 38" in client.post("/medications/log/counts/1", data={
        "counted": "37", "received": "10", "witness": "Sue", "csrf": token}, follow_redirects=True).get_data(as_text=True)
    client.post("/medications/log/counts/1", data={"counted": "37", "received": "10", "witness": "Sue",
                                       "note": "One film missing, reported to director", "csrf": token})
    html = client.get("/medications/log/counts").get_data(as_text=True)
    assert "Discrepancy" in html and "One film missing" in html
    with app.app_context():
        db = get_db()
        c = db.execute("SELECT * FROM med_counts ORDER BY id DESC").fetchone()
        assert (c["expected"], c["counted"], c["witness"]) == (38, 37, "Sue")
        for sql in ("DELETE FROM med_counts", "UPDATE med_counts SET counted = 38"):
            with pytest.raises(Exception):
                db.execute(sql)
        db.rollback()
        assert db.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'med_count_recorded'").fetchone()[0] == 1


def _yes(kind):
    from timeclock.verifications import CHECKLISTS
    return {f"q_{k}": "YES" for k, _ in CHECKLISTS[kind]}


def test_home_inspection_and_employment_verification(client, app):
    from timeclock.db import now
    token = _acct_setup(client, app, "")                                # Ivy=1 (resident), Sue=4 monitor, Cal=5 CM
    today, hm = now().strftime("%Y-%m-%d"), now().strftime("%H:%M")
    cal, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cal, "/verifications")

    # an employer: required fields, then added
    html = cal.post("/verifications/resident/1", data={"kind": "employment", "name": "Acme Roofing", "csrf": ct}
                    ).get_data(as_text=True)
    assert "Enter the work address." in html and "Enter the supervisor." in html
    r = cal.post("/verifications/resident/1", data={
        "kind": "employment", "name": "Acme Roofing", "address": "12 Main St", "phone": "555-0100",
        "contact": "Dee Ross", "contact_role": "Foreman", "position": "Laborer", "schedule": "Mon-Fri 07:00-15:30",
        "pay": "$18/hour", "start_date": today, "csrf": ct})
    assert r.headers["Location"].endswith("/verifications/1")
    html = cal.get("/verifications").get_data(as_text=True)
    assert "Acme Roofing" in html and "Needs first verification" in html and "Not given" in html

    # employer notice
    assert "Enter who was given" in cal.post("/verifications/1/notice", data={
        "given_to": "", "given_on": today, "method": "Phone", "csrf": ct}).get_data(as_text=True)
    cal.post("/verifications/1/notice", data={"given_to": "Dee Ross", "given_on": today, "method": "In person",
                                              "acknowledged": "1", "csrf": ct})

    # can't approve before a verification; a monitor records one
    assert "before marking it" in cal.post("/verifications/1/status", data={
        "status": "VERIFIED", "reason": "ok", "csrf": ct}, follow_redirects=True).get_data(as_text=True)
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/verifications/1")
    bad = {**_yes("employment"), "q_hours": "NO"}
    html = sue.post("/verifications/1/check", data={"date": today, "time": hm, "method": "Site visit",
                                                    "result": "VERIFIED", **bad, "csrf": st}).get_data(as_text=True)
    assert "so the result can" in html
    html = sue.post("/verifications/1/check", data={"date": today, "time": hm, "method": "Site visit",
                                                    "result": "DISCREPANCY", **bad, "csrf": st}).get_data(as_text=True)
    assert "Add a note" in html
    sue.post("/verifications/1/check", data={"date": today, "time": hm, "method": "Site visit", "result": "DISCREPANCY",
                                             "note": "Left at 13:00", **bad, "csrf": st})
    sue.post("/verifications/1/check", data={"date": today, "time": hm, "method": "Phone call to employer",
                                             "contact_name": "Dee Ross", "result": "VERIFIED",
                                             **_yes("employment"), "csrf": st})
    # monitors can't change details or status
    assert sue.post("/verifications/1/status", data={"status": "VERIFIED", "reason": "x", "csrf": st}).status_code == 403
    assert sue.post("/verifications/resident/1", data={"kind": "home", "address": "x", "contact": "y",
                                                       "csrf": st}).status_code == 403
    cal.post("/verifications/1/status", data={"status": "VERIFIED", "reason": "Confirmed by foreman", "csrf": ct})
    html = cal.get("/verifications").get_data(as_text=True)
    assert "Nothing is due." in html and "Next due" in html

    # void the good verification: due again; records can't be edited or deleted
    sue.post("/verifications/checks/2/void", data={"reason": "Wrong resident", "csrf": st})
    assert "Due Now" in cal.get("/verifications").get_data(as_text=True)
    with app.app_context():
        db = get_db()
        for sql in ("DELETE FROM vf_checks", "UPDATE vf_checks SET note = 'x' WHERE id = 1",
                    "DELETE FROM vf_notices", "DELETE FROM vf_records"):
            with pytest.raises(Exception):
                db.execute(sql)
        acts = [r["action"] for r in db.execute("SELECT action FROM audit_log ORDER BY id")]
    for a in ("vf_added", "vf_notice", "vf_checked", "vf_status", "vf_check_voided"):
        assert a in acts

    # a home inspection, then denied (closed, kept on file)
    cal.post("/verifications/resident/1", data={"kind": "home", "address": "4 Elm Ave", "contact": "Rosa Ortiz",
                                                "contact_role": "Mother", "purpose": "Home confinement", "csrf": ct})
    html = cal.get("/verifications/2").get_data(as_text=True)
    assert "No firearms" in html and "may inspect the home at any time" in html
    cal.post("/verifications/2/check", data={"date": today, "time": hm, "method": "Home visit", "result": "DISCREPANCY",
                                             "note": "Shotgun in closet", **{**_yes("home"), "q_weapons": "NO"},
                                             "csrf": ct})
    cal.post("/verifications/2/status", data={"status": "DENIED", "reason": "Firearm in home", "csrf": ct})
    html = cal.get("/verifications").get_data(as_text=True)
    assert "Closed (1)" in html and "Firearm in home" in html
    assert "This record is closed" in cal.post("/verifications/2/check", data={
        "date": today, "time": hm, "method": "Home visit", "result": "VERIFIED", **_yes("home"), "csrf": ct},
    ).get_data(as_text=True)

    # CSV for editors only; the resident can't be deleted now
    assert sue.get("/verifications.csv").status_code == 403
    assert "Acme Roofing" in cal.get("/verifications.csv").get_data(as_text=True)
    r = client.post("/admin/employees/1", data={"action": "delete", "csrf": token}, follow_redirects=True)
    assert "on file, so they" in r.get_data(as_text=True)


def rel_form(**kw):
    from timeclock.db import now
    return {"employee_id": "1", "reg_no": "12345-678", "church": "Grace Chapel", "phone": "555-0177",
            "address": "9 Hill Rd", "city_state_zip": "Springfield, IL 62701", "transport": "Bus",
            "with_whom": "Alone", "plan_date": now().strftime("%Y-%m-%d"), "service_start": "10:00",
            "depart_time": "09:15", "return_time": "12:30", "status": "PENDING", "resident_signed": "1", **kw}


def test_religious_services_requests(client, app):
    from timeclock.db import now
    token = _acct_setup(client, app, "")                                 # Ivy=1, Sue=4 monitor, Cal=5 CM
    cal, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cal, "/movement/religious")
    html = cal.post("/movement/religious/new", data={**rel_form(church="", transport="Car", service_start="08:00"),
                                                     "csrf": ct}).get_data(as_text=True)
    assert "Enter the name of the church" in html and "mode of transportation" in html
    assert "The times must be in order" in html
    r = cal.post("/movement/religious/new", data={**rel_form(), "csrf": ct})
    assert r.status_code == 302 and r.headers["Location"].endswith("/movement/religious/1")

    # a linked movement plan, which can only be changed through the request
    with app.app_context():
        plan = get_db().execute("SELECT * FROM movement_plans").fetchone()
    assert plan["purpose"] == "Religious services" and plan["destination"] == "Grace Chapel"
    assert plan["transport"] == "Bus" and "Springfield" in plan["address"] and "10:00" in plan["notes"]
    assert cal.get(f"/movement/{plan['id']}").headers["Location"].endswith("/movement/religious/1")

    # monitors can view but not add or approve; can't verify before approval
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/movement/religious/1")
    assert sue.post("/movement/religious/new", data={**rel_form(), "csrf": st}).status_code == 403
    assert sue.post("/movement/religious/1", data={**rel_form(status="APPROVED"), "csrf": st}).status_code == 403
    assert "Only an approved" in sue.post("/movement/religious/1/verify", data={"bulletin_returned": "1", "csrf": st},
                                          follow_redirects=True).get_data(as_text=True)

    # approve (program manager) with times already past, so it shows as waiting for verification
    early = rel_form(status="APPROVED", depart_time="00:01", service_start="00:02", return_time="00:03")
    cal.post("/movement/religious/1", data={**early, "csrf": ct})
    with app.app_context():
        rr = get_db().execute("SELECT * FROM religious_requests").fetchone()
        assert rr["approved_by"] == "Cal" and get_db().execute("SELECT status FROM movement_plans").fetchone()[0] == "APPROVED"
    if now().strftime("%H:%M") > "00:03":
        assert "Waiting For Verification (1)" in sue.get("/movement/religious").get_data(as_text=True)
        html = sue.post("/movement/religious/1/verify", data={"bulletin_returned": "0", "verify_note": "",
                                                              "csrf": st}, follow_redirects=True).get_data(as_text=True)
        assert "add a note" in html
        sue.post("/movement/religious/1/verify", data={"bulletin_returned": "1", "csrf": st})
        html = sue.get("/movement/religious").get_data(as_text=True)
        assert "Bulletin returned" in html and "Waiting for verification" not in html
        # verified: locked in the app and the database
        assert "has been verified and" in cal.post("/movement/religious/1", data={**early, "church": "Other", "csrf": ct},
                                 follow_redirects=True).get_data(as_text=True)
        with app.app_context():
            assert get_db().execute("SELECT church FROM religious_requests").fetchone()[0] == "Grace Chapel"
            with pytest.raises(Exception):
                get_db().execute("UPDATE religious_requests SET bulletin_returned = 0")
            with pytest.raises(Exception):
                get_db().execute("DELETE FROM religious_requests")
            acts = [r["action"] for r in get_db().execute("SELECT action FROM audit_log")]
        assert {"religious_created", "religious_updated", "religious_verified"} <= set(acts)
        html = sue.get("/movement/religious/1/print").get_data(as_text=True)
        assert "REQUEST TO ATTEND RELIGIOUS SERVICES" in html and "Grace Chapel" in html and "12345-678" in html

    # copy to next week carries the register number and church, pending and unsigned
    html = cal.get("/movement/religious/new?copy=1").get_data(as_text=True)
    assert 'value="Grace Chapel"' in html and 'value="12345-678"' in html
    assert re.search(r'option value="PENDING"\s+selected', html)


def it_form(**kw):
    from timeclock.db import now
    d = {"employee_id": "1", "reg_no": "55501-112", "plan_date": (now() + timedelta(days=1)).strftime("%Y-%m-%d"),
         "transport": "Bus", "depart_time": "07:00", "return_time": "17:30", "status": "PENDING",
         "s1_arrive": "07:45", "s1_depart": "16:00", "s1_purpose": "W", "s1_name": "Acme Roofing",
         "s1_address": "12 Main St, Riverside 92501", "s1_phone": "951-555-0100",
         "s2_arrive": "16:30", "s2_depart": "17:00", "s2_purpose": "M", "s2_name": "Valley Clinic",
         "s2_address": "8 Oak Ave, Riverside 92501", "s2_phone": "951-555-0111", "s2_comments": "Follow-up"}
    d.update(kw)
    return d


def test_movement_plan_itineraries(client, app):
    token = _acct_setup(client, app, "")                                 # Ivy=1, Sue=4 monitor, Cal=5 CM
    client.post("/admin/locations/1", data={"name": "Main Site", "code": "main", "active": "on", "count_times": "",
                                            "address": "1 Center Rd, Riverside 92509", "phone": "951-555-4840",
                                            "csrf": token})
    cal, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cal, "/movement/itineraries")
    html = cal.get("/movement/itineraries/new?resident=1").get_data(as_text=True)
    assert "Conditions Statement" in html and "Job Search-JS" in html

    # validation: order of times, stop details, approval needs the acknowledgement
    html = cal.post("/movement/itineraries/new", data={**it_form(s2_arrive="15:00", s2_phone=""), "csrf": ct}
                    ).get_data(as_text=True)
    assert "must run in order" in html and "Stop 2: enter the area code" in html
    html = cal.post("/movement/itineraries/new", data={**it_form(status="APPROVED"), "csrf": ct}).get_data(as_text=True)
    assert "must acknowledge the conditions" in html
    # work then community time needs a program director exception
    ct_stop = {"s2_purpose": "CT", "s2_name": "Mall", "s2_comments": ""}
    html = cal.post("/movement/itineraries/new", data={**it_form(**ct_stop), "csrf": ct}).get_data(as_text=True)
    assert "return to the facility after work" in html
    r = cal.post("/movement/itineraries/new", data={**it_form(**ct_stop, pd_exception="1", pd_name="Dr. Gray",
                                                              pd_reason="Store on the way home"), "csrf": ct})
    assert r.status_code == 302

    r = cal.post("/movement/itineraries/new", data={**it_form(resident_ack="1", status="APPROVED"), "csrf": ct})
    assert r.headers["Location"].endswith("/movement/itineraries/2")
    with app.app_context():
        db = get_db()
        it = db.execute("SELECT * FROM itineraries WHERE id = 2").fetchone()
        plan = db.execute("SELECT * FROM movement_plans WHERE id = ?", (it["plan_id"],)).fetchone()
        stops = db.execute("SELECT * FROM itinerary_stops WHERE itinerary_id = 2 ORDER BY seq").fetchall()
    assert it["approved_by"] == "Cal" and it["ack_recorded_by"] == "Cal"
    assert plan["status"] == "APPROVED" and plan["depart_time"] == "07:00" and plan["return_time"] == "17:30"
    assert plan["destination"] == "Acme Roofing + 1 more stop" and plan["purpose"] == "Employment"
    assert [s["name"] for s in stops] == ["Acme Roofing", "Valley Clinic"]
    assert cal.get(f"/movement/{plan['id']}").headers["Location"].endswith("/movement/itineraries/2")

    # changing an approved itinerary sends it back for acknowledgement and approval
    html = cal.post("/movement/itineraries/2", data={**it_form(resident_ack="1", status="APPROVED", s2_comments="Labs"),
                                                     "csrf": ct}, follow_redirects=True).get_data(as_text=True)
    assert "needs the resident" in html
    with app.app_context():
        it = get_db().execute("SELECT * FROM itineraries WHERE id = 2").fetchone()
    assert it["approved_by"] is None and it["resident_ack"] == 0

    # monitors view and record call-ins, but can't change the request
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/movement/itineraries/2")
    assert sue.post("/movement/itineraries/2", data={**it_form(), "csrf": st}).status_code == 403
    assert "add a note" in sue.post("/movement/itineraries/2/call", data={"location": "Gas station", "on_plan": "0",
                                    "csrf": st}, follow_redirects=True).get_data(as_text=True)
    sue.post("/movement/itineraries/2/call", data={"location": "Leaving Acme for the clinic", "on_plan": "1", "csrf": st})
    with app.app_context():
        with pytest.raises(Exception):
            get_db().execute("DELETE FROM itinerary_calls")
        with pytest.raises(Exception):
            get_db().execute("DELETE FROM itineraries")
        acts = {r["action"] for r in get_db().execute("SELECT action FROM audit_log")}
    assert {"itinerary_created", "itinerary_updated", "itinerary_call"} <= acts

    html = sue.get("/movement/itineraries/2/print").get_data(as_text=True)
    assert "MOVEMENT PLAN – REQUEST AND APPROVAL" in html and "1 Center Rd" in html and "951-555-4840" in html
    assert "Valley Clinic" in html and "CONDITIONS STATEMENT" in html
    html = sue.get("/movement/itineraries").get_data(as_text=True)
    assert "Acme Roofing" in html and "PD exception" in html
    # copy to another day keeps the stops, pending and unacknowledged
    html = cal.get("/movement/itineraries/new?copy=2").get_data(as_text=True)
    assert 'value="Valley Clinic"' in html and 'value="55501-112"' in html


def test_register_numbers(client, app):
    from timeclock.db import normalize_reg
    assert normalize_reg("12345678") == normalize_reg(" 12345 678") == "12345-678"
    assert normalize_reg("1234-5678") is None and normalize_reg("123456789") is None
    token = _acct_setup(client, app, "")                                 # Ivy=1, Rex=2, Hal=3 residents
    html = client.get("/admin/residents").get_data(as_text=True)
    assert "Residents Without A Register Number (3)" in html
    assert "3</span>Residents Without A Reg. #" in client.get("/admin").get_data(as_text=True)

    # bulk assignment: format, duplicates, blanks skipped
    r = client.post("/admin/employees/reg-numbers", data={"reg_1": "11111222", "reg_2": "11111-222", "reg_3": "12-34",
                                                          "csrf": token}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Ivy (11111-222)" in html and "already belongs to Ivy" in html and "isn" in html
    assert "Residents Without A Register Number (2)" in html
    client.post("/admin/employees/reg-numbers", data={"reg_2": "22222-333", "csrf": token})

    # new resident with a number; staff can't have one; numbers are corrected, not removed
    client.post("/admin/employees", data={"name": "Zed", "tag_uid": "Z1", "category": "in_house_resident",
                                          "reg_no": "33333 444", "csrf": token})
    assert "Only residents" in client.post("/admin/employees", data={
        "name": "Amy", "tag_uid": "A9", "category": "administrative", "reg_no": "44444-555", "csrf": token},
        follow_redirects=True).get_data(as_text=True)
    edit = {"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "active": "on", "csrf": token}
    assert "corrected but not removed" in client.post("/admin/employees/1", data={**edit, "reg_no": ""},
                                                      follow_redirects=True).get_data(as_text=True)
    client.post("/admin/employees/1", data={**edit, "reg_no": "11111-223"})
    with app.app_context():
        regs = dict(get_db().execute("SELECT name, reg_no FROM employees WHERE reg_no IS NOT NULL").fetchall())
        audits = [r["details"] for r in get_db().execute(
            "SELECT details FROM audit_log WHERE action = 'employee_updated'")]
        with pytest.raises(Exception):
            get_db().execute("UPDATE employees SET reg_no = '11111-223' WHERE id = 2")
    assert regs == {"Ivy": "11111-223", "Rex": "22222-333", "Zed": "33333-444"}
    assert any("11111-222" in a and "11111-223" in a for a in audits)

    # request forms: filled from the record, must match it, and a missing one is saved to the record
    cal, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cal, "/movement/religious")
    assert 'value="11111-223"' in cal.get("/movement/religious/new?resident=1").get_data(as_text=True)
    html = cal.post("/movement/religious/new", data={**rel_form(reg_no="99999-000"), "csrf": ct}).get_data(as_text=True)
    assert "match the resident" in html
    assert cal.post("/movement/religious/new", data={**rel_form(reg_no=""), "csrf": ct}).status_code == 302
    cal.post("/movement/itineraries/new", data={**it_form(employee_id="3", reg_no="55555666"), "csrf": ct})
    with app.app_context():
        assert get_db().execute("SELECT reg_no FROM employees WHERE id = 3").fetchone()[0] == "55555-666"
        assert get_db().execute("SELECT reg_no FROM religious_requests").fetchone()[0] == "11111-223"
    assert "Residents without a register number" not in client.get("/admin/employees").get_data(as_text=True)


def hd_form(**kw):
    from timeclock.db import now
    d = {"employee_id": "3", "reg_no": "77777-888", "plan_date": (now() + timedelta(days=1)).strftime("%Y-%m-%d"),
         "transport": ["Bus", "Walk"], "home_address": "4 Elm Ave, Riverside", "home_phone": "951-555-0123",
         "depart_time": "08:00", "return_time": "14:00", "status": "PENDING",
         "s1_arrive": "08:30", "s1_depart": "10:00", "s1_location": "Valley Clinic", "s1_address": "8 Oak Ave",
         "s1_phone": "951-555-0111",
         "s2_arrive": "10:30", "s2_depart": "11:00", "s2_location": "Rite Pharmacy", "s2_address": "9 Pine St",
         "s2_phone": "951-555-0144"}
    d.update(kw)
    return d


def test_home_detention_movement_plans(client, app):
    from timeclock.db import fmt, now
    token = _acct_setup(client, app, "")                                 # Ivy=1 in house, Hal=3 home detention
    cal, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cal, "/movement/home-detention")
    html = cal.get("/movement/home-detention/new").get_data(as_text=True)
    assert "Hal" in html and ">Ivy<" not in html and "MUST call the RRC" in html

    # validation: home detention only, at least one mode, time order, signature before approval
    html = cal.post("/movement/home-detention/new", data={**hd_form(employee_id="1", transport=[], s2_arrive="09:00"),
                                                         "csrf": ct}).get_data(as_text=True)
    assert "Pick a Home Detention Resident" in html and "at least one mode" in html and "must run in order" in html
    assert "must sign" in cal.post("/movement/home-detention/new", data={**hd_form(status="APPROVED"), "csrf": ct}
                                   ).get_data(as_text=True)
    r = cal.post("/movement/home-detention/new", data={**hd_form(status="APPROVED", resident_signed="1"), "csrf": ct})
    assert r.headers["Location"].endswith("/movement/home-detention/1")
    with app.app_context():
        db = get_db()
        hd = db.execute("SELECT * FROM hd_plans").fetchone()
        plan = db.execute("SELECT * FROM movement_plans WHERE id = ?", (hd["plan_id"],)).fetchone()
        assert db.execute("SELECT reg_no FROM employees WHERE id = 3").fetchone()[0] == "77777-888"
    assert hd["transport"] == "Bus, Walk" and hd["approved_by"] == "Cal" and hd["signed_recorded_by"] == "Cal"
    assert plan["status"] == "APPROVED" and plan["destination"] == "Valley Clinic + 1 more stop"
    assert cal.get(f"/movement/{plan['id']}").headers["Location"].endswith("/movement/home-detention/1")

    # a plan whose leave time has passed can't be approved
    past = hd_form(plan_date=now().strftime("%Y-%m-%d"), depart_time="00:00", s1_arrive="00:00", s1_depart="00:00",
                   s2_arrive="00:00", s2_depart="00:00", return_time="23:59", status="APPROVED", resident_signed="1")
    if now().strftime("%H:%M") > "00:00":
        assert "approved before the resident leaves" in cal.post("/movement/home-detention/new",
                                                                 data={**past, "csrf": ct}).get_data(as_text=True)

    # an approved plan is changed only through a called-in change, by any staff member
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/movement/home-detention/1")
    changed = hd_form(s2_location="CVS Pharmacy", s2_address="1 Main St")
    html = sue.post("/movement/home-detention/1", data={**changed, "csrf": st}).get_data(as_text=True)
    assert "what the resident asked to change" in html
    hm = now().strftime("%H:%M")
    r = sue.post("/movement/home-detention/1", data={**changed, "called_at": hm,
                                                     "change_reason": "Prescription moved to CVS", "csrf": st})
    assert r.status_code == 302
    assert "Nothing changed" in sue.post("/movement/home-detention/1", data={
        **changed, "called_at": hm, "change_reason": "again", "csrf": st}).get_data(as_text=True)
    with app.app_context():
        db = get_db()
        c = db.execute("SELECT * FROM hd_changes").fetchone()
        assert c["approved_by"] == "Sue" and "Rite Pharmacy" in c["before"] and "CVS Pharmacy" in c["after"]
        assert db.execute("SELECT status FROM movement_plans WHERE id = ?", (hd["plan_id"],)).fetchone()[0] == "APPROVED"
        with pytest.raises(Exception):
            db.execute("DELETE FROM hd_changes")
        with pytest.raises(Exception):
            db.execute("DELETE FROM hd_plans")
        # the resident has now left home: the leave time and stops already started can't change
        db.execute("UPDATE movement_plans SET plan_date = ?, depart_time = '00:00' WHERE id = ?",
                   (now().strftime("%Y-%m-%d"), hd["plan_id"]))
        db.execute("UPDATE hd_stops SET arrive = '00:01', depart = '00:02' WHERE seq = 1")
        db.execute("UPDATE hd_stops SET arrive = '23:57', depart = '23:58' WHERE seq = 2")
        db.execute("UPDATE movement_plans SET return_time = '23:59' WHERE id = ?", (hd["plan_id"],))
        db.commit()
    if "00:02" < now().strftime("%H:%M") < "23:57":
        same = dict(plan_date=now().strftime("%Y-%m-%d"), s1_arrive="00:01", s1_depart="00:02", s2_arrive="23:57",
                    s2_depart="23:58", return_time="23:59", s2_location="CVS Pharmacy", s2_address="1 Main St")
        moved = hd_form(**{**same, "depart_time": "00:01", "s1_location": "Other Clinic"})
        html = sue.post("/movement/home-detention/1", data={**moved, "called_at": hm, "change_reason": "x",
                                                            "csrf": st}).get_data(as_text=True)
        assert "already left home" in html and "already started" in html
        # a later stop that hasn't started can still be changed
        ok = hd_form(**{**same, "depart_time": "00:00", "s2_location": "Walgreens"})
        r = sue.post("/movement/home-detention/1", data={**ok, "called_at": hm, "change_reason": "Store closed",
                                                         "csrf": st})
        assert r.status_code == 302
    html = sue.get("/movement/home-detention/1").get_data(as_text=True)
    assert "Prescription moved to CVS" in html
    assert "HOME DETENTION ACCOUNTABILITY MOVEMENT PLAN" in sue.get("/movement/home-detention/1/print").get_data(as_text=True)
    # Case Managers can cancel an approved plan; monitors can't
    assert sue.post("/movement/home-detention/1", data={"action": "cancel", "change_reason": "x", "csrf": st}
                    ).status_code == 403
    cal.post("/movement/home-detention/1", data={"action": "cancel", "change_reason": "Doctor rescheduled", "csrf": ct})
    with app.app_context():
        assert get_db().execute("SELECT status FROM movement_plans WHERE id = ?", (hd["plan_id"],)).fetchone()[0] == "CANCELLED"
    acts = None
    with app.app_context():
        acts = {r["action"] for r in get_db().execute("SELECT action FROM audit_log")}
    assert {"hd_created", "hd_change_approved", "hd_updated"} <= acts


def test_resident_daily_travel_log(client, app):
    from timeclock.db import fmt, now
    token = _acct_setup(client, app, "")                                 # Ivy=1, Sue=4 monitor
    today = now().strftime("%Y-%m-%d")
    with app.app_context():                                              # an approved plan covering the whole day
        get_db().execute("""INSERT INTO movement_plans (employee_id, plan_date, depart_time, return_time, destination,
                            purpose, status, created_by, created_at) VALUES (1, ?, '00:00', '23:59', 'Acme Roofing',
                            'Employment', 'APPROVED', 'x', ?)""", (today, fmt(now())))
        get_db().execute("UPDATE employees SET reg_no = '12345-678' WHERE id = 1")
        get_db().commit()
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/movement/travel")
    html = sue.get(f"/movement/travel?employee=1&date={today}").get_data(as_text=True)
    assert "12345-678" in html and "00:00–23:59" in html

    base = {"employee_id": "1", "log_date": today, "date": today, "place": "Acme Roofing",
            "address": "12 Main St", "phone": "951-555-0100", "csrf": st}
    html = sue.post("/movement/travel", data={**base, "time": "25:00", "place": ""}).get_data(as_text=True)
    assert "24-hour time" in html and "location and its address" in html
    later = (now() + timedelta(hours=2))
    if later.date() == now().date():
        assert "in the future" in sue.post("/movement/travel", data={**base, "time": later.strftime("%H:%M")}
                                           ).get_data(as_text=True)
    hm = now().strftime("%H:%M")
    r = sue.post("/movement/travel", data={**base, "time": hm}, follow_redirects=True)
    assert "Entry added." in r.get_data(as_text=True)
    # outside any approved plan (the next day has none)
    with app.app_context():
        get_db().execute("UPDATE movement_plans SET status = 'CANCELLED'")
        get_db().commit()
    r = sue.post("/movement/travel", data={**base, "time": hm, "place": "Gas station"}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "outside the resident" in html and "Outside approved plan" in html

    # void with a reason; entries can't be edited or deleted
    assert "Give the reason" in sue.post("/movement/travel/1/void", data={"reason": "", "csrf": st},
                                         follow_redirects=True).get_data(as_text=True)
    sue.post("/movement/travel/1/void", data={"reason": "Wrong resident", "csrf": st})
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT void_reason FROM travel_log WHERE id = 1").fetchone()[0] == "Wrong resident"
        for sql in ("DELETE FROM travel_log", "UPDATE travel_log SET place = 'x' WHERE id = 2"):
            with pytest.raises(Exception):
                db.execute(sql)
        acts = {r["action"] for r in db.execute("SELECT action FROM audit_log")}
    assert {"travel_logged", "travel_voided"} <= acts
    html = sue.get(f"/movement/travel?date={today}").get_data(as_text=True)
    assert "Logs For" in html and "Ivy" in html
    html = sue.get(f"/movement/travel/print?employee=1&date={today}").get_data(as_text=True)
    assert "RESIDENT DAILY TRAVEL LOG" in html and "Gas station" in html and "Acme Roofing" not in html
    assert "12345-678" in html
    # staff in another category can't log for non-residents
    assert sue.get(f"/movement/travel/print?employee=4&date={today}").status_code == 404


def test_ios_app_integration(app):
    from timeclock.native import is_outdated
    assert is_outdated("1.0", "1.1") and not is_outdated("1.2", "1.1") and not is_outdated("2", "1.10")
    assert not is_outdated(None, "9.0")
    ua = {"User-Agent": "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 SMonitorApp/1.0"}
    browser = app.test_client()
    ios = app.test_client()

    # the app's launch check
    assert browser.get("/app/config").get_json()["app_version"] is None
    cfg = ios.get("/app/config", headers=ua).get_json()
    assert cfg["app_version"] == "1.0" and cfg["supported"] and cfg["min_app_version"] == "1.0"
    app.config["MIN_APP_VERSION"] = "1.1"
    assert ios.get("/app/config", headers=ua).get_json()["supported"] is False

    # pages know they're in the app, and say when it's too old
    html = ios.get("/staff/login", headers=ua).get_data(as_text=True)
    assert 'class="in-app"' in html and "no longer\n    supported" in html
    html = browser.get("/staff/login").get_data(as_text=True)
    assert 'class="in-app"' not in html and "no longer" not in html
    app.config["MIN_APP_VERSION"] = "1.0"

    # universal links only once the app's ID is set
    assert browser.get("/.well-known/apple-app-site-association").status_code == 404
    app.config["IOS_APP_ID"] = "A1B2C3D4E5.com.example.timeclock"
    data = browser.get("/.well-known/apple-app-site-association").get_json()
    detail = data["applinks"]["details"][0]
    assert detail["appIDs"] == ["A1B2C3D4E5.com.example.timeclock"]
    assert {"/": "/api/*", "exclude": True} in detail["components"]

    # the audit log records entries made from the app
    token = re.search(r'name="csrf" value="([^"]+)"', ios.get("/admin/login", headers=ua).get_data(as_text=True)).group(1)
    ios.post("/admin/login", headers=ua, data={"setup_key": "pw", "name": "Pat Boss", "username": "boss",
                                               "password": ADMIN_PW, "confirm": ADMIN_PW, "accept": "1", "csrf": token})
    with app.app_context():
        ips = [r["ip"] for r in get_db().execute("SELECT ip FROM audit_log")]
        from timeclock.security import verify_chain
        assert verify_chain()[0]
    assert any(ip.endswith("iOS app 1.0") for ip in ips)
def test_home_detention_call_log_and_monitor_checkins(client, app):
    from timeclock.db import now as real_now
    token = login(client)
    for name, uid, cat in [("Hank", "HD1", "home_detention_resident"), ("Dora", "HD2", "home_detention_resident"),
                           ("Ivy", "I1", "in_house_resident")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    t = real_now() - timedelta(minutes=1)
    when = {"date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M")}

    def post(**kw):
        return client.post("/accountability/home-detention", data={**when, "csrf": token, **kw}, follow_redirects=True)

    # Before any contact, everyone is flagged as never reached.
    html = client.get("/accountability/calls").get_data(as_text=True)
    assert "Never reached" in html and "Hank" in html and "<strong>Ivy</strong>" not in html
    # One Call Log: Home Detention entries share the page with official calls, with no page or tab of their own.
    assert "Home Detention · Last Contact" in html and "Official Call" in html and ">Home Detention</a>" not in html
    acct = client.get("/accountability").get_data(as_text=True)
    assert "Home Detention · 2 Need Attention" in acct and "<strong>Hank</strong>" in acct
    # The old address still works.
    r = client.get("/home-detention?kind=call_in")
    assert r.status_code == 301 and r.headers["Location"].endswith("/accountability/calls?type=call_in")
    assert client.get("/accountability/home-detention").headers["Location"].endswith("/accountability/calls")
    assert client.post("/home-detention", data={"csrf": token}).status_code == 308

    r = post(kind="call_in", employee_id=1, method="Caller ID matches approved phone", location="Home, 12 Oak St",
             phone="555-0100", location_result="VERIFIED")
    assert "Resident call-in logged for Hank" in r.get_data(as_text=True)
    r = post(kind="check_in", employee_id=2, method="Phone call to resident", contact_result="NO_CONTACT")
    assert "Monitor check-in logged for Dora" in r.get_data(as_text=True)
    post(kind="check_in", employee_id=1, method="Home visit", contact_result="REACHED", location="Home",
         location_result="UNVERIFIED", note="Not at the door at first")

    # Rejected: in-house resident, check-in without a contact result, nothing ticked,
    # verified with no contact, a method from the other list.
    for bad in [dict(kind="call_in", employee_id=3, method="Video call", location_result="VERIFIED"),
                dict(kind="check_in", employee_id=1, method="Home visit", location_result="VERIFIED"),
                dict(kind="call_in", employee_id=1, method="Video call"),
                dict(kind="check_in", employee_id=1, method="Home visit", contact_result="NO_CONTACT",
                     location_result="VERIFIED"),
                dict(kind="call_in", employee_id=1, method="Home visit", location_result="VERIFIED")]:
        post(**bad)
    with app.app_context():
        rows = [tuple(r) for r in get_db().execute(
            "SELECT kind, employee_id, location, location_result, contact_result FROM hd_calls ORDER BY id")]
    assert rows == [("call_in", 1, "Home, 12 Oak St", "VERIFIED", None),
                    ("check_in", 2, "", "UNVERIFIED", "NO_CONTACT"),       # no contact: not verified
                    ("check_in", 1, "Home", "UNVERIFIED", "REACHED")]

    html = client.get("/accountability/calls").get_data(as_text=True)
    assert "Last check: location not verified" in html          # Hank: reached, location not verified
    assert "Never reached" in html                               # Dora: only a no-contact check
    assert "Calls (3)" in html and "Monitor Check-In" in html
    # Shows in the Log Book timeline and the audit log.
    book = client.get(f"/logbook?start={when['date']}&system=1").get_data(as_text=True)
    assert "Resident call-in" in book and "Monitor check-in" in book and "at Home, 12 Oak St" in book
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action = 'hd_call_added'").fetchone()[0] == 3

    # A fresh verified call-in clears Hank's flag; the admin can void, and voided entries stay listed.
    post(kind="call_in", employee_id=1, method="Video call", location="Home", location_result="VERIFIED")
    html = client.get("/accountability/calls").get_data(as_text=True)
    hank = html.split("<strong>Hank</strong>")[1].split("</tr>")[0]
    assert ">OK<" in hank
    client.post("/accountability/home-detention/4/void", data={"reason": "Wrong resident", "csrf": token})
    html = client.get("/accountability/calls").get_data(as_text=True)
    assert "VOID" in html and "Wrong resident" in html
    # Filters and the CSV cover both kinds of entry.
    html = client.get("/accountability/calls?type=check_in").get_data(as_text=True)
    assert "Calls (2)" in html
    csv_text = client.get("/admin/calls.csv").get_data(as_text=True)
    assert ",Resident Call-In,Hank,Home Detention Residents," in csv_text and ",Home, 12 Oak St," not in csv_text
    assert "Caller ID matches approved phone,Verified,\"Home, 12 Oak St\"" in csv_text
    hank = html.split("<strong>Hank</strong>")[1].split("</tr>")[0]
    assert "Last check: location not verified" in hank

    # Staff can log too, but can't void; other categories need staff login.
    with app.app_context():
        from timeclock.security import hash_password
        get_db().execute("INSERT INTO employees (name, tag_uid, category, username, password_hash, created_at) "
                         "VALUES ('Mo', 'M1', 'security_monitor', 'mo', ?, '2026-01-01T00:00:00')",
                         (hash_password("monitor-pass-123"),))
        get_db().commit()
    staff, _ = staff_login(app, "mo", "monitor-pass-123")
    stoken = csrf_from(staff, "/accountability/calls")
    r = staff.post("/accountability/home-detention", data={**when, "csrf": stoken, "kind": "check_in", "employee_id": 2,
                                            "method": "GPS / electronic monitoring", "contact_result": "REACHED",
                                            "location": "Approved job site", "location_result": "VERIFIED"},
                   follow_redirects=True)
    assert "Monitor check-in logged for Dora" in r.get_data(as_text=True)
    assert staff.post("/accountability/home-detention/5/void", data={"reason": "x", "csrf": stoken}).status_code == 403
    assert app.test_client().get("/accountability/calls").status_code == 302


def test_audit_log_details_in_plain_language(client, app):
    from timeclock.audit_view import describe
    names = {"people": {7: "Hank Rivera"}, "sites": {1: "Main Site"}}

    def text(d):
        return " · ".join(f"{l}: {t}" if l else t for l, t in describe(d, names))

    assert text('{"employee_id": 7, "kind": "bag_check", "result": "CLEAR", "ts": "2026-12-05T01:47:00"}') == \
        "Person: Hank Rivera · Type: Bag Check · Result: Clear · Time: Dec 05 01:47"
    assert text('{"ba": "NEG", "before": {"ba": "NEG", "ua": "POS"}, "ua": "NEG"}') == "BA: Negative · UA: Positive → Negative"
    assert text('{"active": [1, 0], "name": ["Ivy", "Ivy Lane"]}') == "Name: Ivy → Ivy Lane · Active: Active → Inactive"
    assert text('{"from": "PENDING", "reason": "ok", "to": "VERIFIED"}') == "Status: Pending → Verified · Reason: ok"
    assert text('{"changes": {"stops": [[{"a": 1}], [{"a": 2}]]}}') == "Stops: changed"
    assert text('{"contact_phone": "", "location_id": 1, "names": ["A", "B"]}') == "Site: Main Site · Names: A, B"
    assert text("") == "" and text("not json") == "not json" and text('{"x": {"y": object}}') != ""

    # On the page: readable pieces, not raw JSON; the CSV keeps the exact stored details.
    token = login(client)
    client.post("/admin/employees", data={"name": "Hank", "tag_uid": "HD1", "category": "home_detention_resident",
                                          "csrf": token})
    html = client.get("/admin/audit").get_data(as_text=True)
    assert "<b>Category:</b> Home Detention Residents" in html and "home_detention_resident" not in html
    csv_text = client.get("/admin/audit.csv").get_data(as_text=True)
    assert '""category"": ""home_detention_resident""' in csv_text


def test_resident_description_and_photo(client, app):
    import io
    from timeclock.db import now
    token = _acct_setup(client, app, "")                     # Ivy=1 resident, Sue=4 monitor (site 1)
    base = {"action": "save", "name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "active": "on",
            "csrf": token}
    today = now().date()
    dob = today.replace(year=today.year - 34).strftime("%Y-%m-%d") if not (today.month == 2 and today.day == 29) \
        else "1990-03-01"
    good = {**base, "dob": dob, "sex": "F", "height_ft": "5", "height_inch": "7", "weight_lb": "142",
            "eye_color": "Brown", "hair_color": "Black", "marks": "Rose tattoo on left forearm"}

    # Bad values are refused and nothing is saved.
    for bad, msg in [({"dob": "1900-01-01"}, "Check the date of birth"), ({"height_ft": "9"}, "feet (3 to 7)"),
                     ({"weight_lb": "heavy"}, "Enter weight in pounds"), ({"eye_color": "Purple"}, "eye color"),
                     ({"sex": "X"}, "Pick Male or Female")]:
        r = client.post("/admin/employees/1", data={**good, **bad}, follow_redirects=True)
        assert msg in r.get_data(as_text=True), msg
    with app.app_context():
        assert get_db().execute("SELECT dob FROM employees WHERE id = 1").fetchone()[0] is None

    client.post("/admin/employees/1", data=good)
    with app.app_context():
        row = get_db().execute("SELECT * FROM employees WHERE id = 1").fetchone()
        assert (row["dob"], row["sex"], row["height_in"], row["weight_lb"], row["eye_color"], row["hair_color"]) == \
            (dob, "F", 67, 142, "Brown", "Black")
    html = client.get("/admin/employees/1").get_data(as_text=True)
    assert "Age 34" in html or dob == "1990-03-01"
    audit_html = client.get("/admin/audit").get_data(as_text=True)
    assert "<b>Height:</b> — → 5′ 7″" in audit_html and "<b>Weight:</b> — → 142 lb" in audit_html

    # Staff see the description where they need to recognise the resident.
    report = client.get("/reports/residents/1").get_data(as_text=True)
    assert "5′ 7″" in report and "142 lb" in report and "Rose tattoo" in report and "No photo" in report

    # Photos: only real images, under the limit.
    def upload(data, name="p.jpg", **kw):
        return client.post("/admin/employees/1/photo", data={"csrf": token, "photo": (io.BytesIO(data), name), **kw},
                           content_type="multipart/form-data", follow_redirects=True).get_data(as_text=True)
    assert "Use a JPEG, PNG or WebP" in upload(b"<html>not a photo</html>", "evil.jpg")
    assert "too large" in upload(b"\xff\xd8\xff" + b"0" * (5 * 1024 * 1024 + 10))
    jpg = b"\xff\xd8\xff\xe0" + b"fake-jpeg-body"
    assert "Photo saved for Ivy" in upload(jpg)
    r = client.get("/residents/1/photo")
    assert r.status_code == 200 and r.data == jpg and r.mimetype == "image/jpeg" and "no-store" in r.headers["Cache-Control"]
    png = b"\x89PNG\r\n\x1a\n" + b"fake-png"
    upload(png, "new.png")
    assert client.get("/residents/1/photo").data == png
    with app.app_context():
        import os
        assert len(os.listdir(app.config["PHOTO_DIR"])) == 2                      # the old photo is kept
        acts = [r[0] for r in get_db().execute("SELECT action FROM audit_log WHERE action LIKE 'photo_%'")]
    assert acts == ["photo_added", "photo_replaced"]

    # Signed-in staff can see it; nobody else can, and staff can't upload.
    sue, _ = staff_login(app, "sue", STAFF_PW)
    assert sue.get("/residents/1/photo").status_code == 200
    assert app.test_client().get("/residents/1/photo").status_code == 302
    st = csrf_from(sue, "/staff")
    assert sue.post("/admin/employees/1/photo", data={"csrf": st, "photo": (io.BytesIO(jpg), "p.jpg")},
                    content_type="multipart/form-data").status_code in (302, 403)
    assert client.get("/residents/1/photo").data == png
    assert client.get("/residents/4/photo").status_code == 404                       # not a resident

    # Removing keeps the file; the record shows no photo.
    upload(b"", remove="1")
    client.post("/admin/employees/1/photo", data={"csrf": token, "action": "remove"})
    assert client.get("/residents/1/photo").status_code == 404
    with app.app_context():
        assert len(os.listdir(app.config["PHOTO_DIR"])) == 2


def live(client):
    return client.get("/api/changes").json


def test_live_changes_move_on_new_entries(client, app):
    v0 = live(client)                                          # counts only, no sign-in needed
    assert set(v0) == {"logs", "audit"}
    add_emp(app, "Ana", "A1")
    v1 = live(client)
    assert v1["logs"] > v0["logs"]
    client.post("/api/scan", json={"uid": "A1"})               # new scan
    v2 = live(client)
    assert v2["logs"] > v1["logs"]
    with app.app_context():                                    # any log table, e.g. the Log Book
        db = get_db()
        db.execute("INSERT INTO logbook (ts, kind, category, details, created_by, created_at) "
                   "VALUES ('2026-11-27T08:00:00', 'onsite', 'Round', 'Headcount', 'Mo', '2026-11-27T08:00:00')")
        db.commit()
    v3 = live(client)
    assert v3["logs"] > v2["logs"]
    with app.app_context():                                    # sign-in bookkeeping isn't shown anywhere
        get_db().execute("UPDATE employees SET failed_attempts = 2, last_login_at = 'x'")
        get_db().commit()
    assert live(client) == v3
    login(client)                                              # the audit log has its own counter
    v4 = live(client)
    assert v4["audit"] > v3["audit"]


def test_live_pages_carry_version_and_viewing_changes_nothing(client, app):
    """Viewing a page must never move the counters, or open pages would redraw forever."""
    login(client)
    add_emp(app, "Ana", "A1")
    client.post("/api/scan", json={"uid": "A1"})
    html = client.get("/admin/logs").get_data(as_text=True)
    assert 'data-live-watch="logs"' in html and "data-live-version=" in html
    assert 'data-live-watch="logs audit"' in client.get("/admin/audit").get_data(as_text=True)
    paths = [r.rule for r in app.url_map.iter_rules()
             if "GET" in r.methods and not r.arguments and not r.rule.startswith(("/static", "/api/"))
             and not r.rule.endswith(".csv")]
    before = live(client)
    for _ in range(2):
        for p in paths:
            client.get(p, headers={"X-Live-Refresh": "1"})
    assert live(client)["logs"] == before["logs"]


def test_live_refresh_is_not_activity(client, app):
    login(client)
    with client.session_transaction() as s:
        s["last_seen"] -= 10 * 60
        seen = s["last_seen"]
    client.get("/admin/logs", headers={"X-Live-Refresh": "1"})   # a live redraw
    client.get("/api/changes")
    with client.session_transaction() as s:
        assert s["last_seen"] == seen
    client.get("/admin/logs")                                    # a real page view
    with client.session_transaction() as s:
        assert s["last_seen"] > seen


def test_archive_and_restore(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})
    anon = app.test_client()
    anon.post("/api/scan", json={"uid": "I1"})                                   # Ivy is onsite
    html = client.post("/admin/employees/1", data={"action": "archive", "archive_reason": "Released",
                                                   "csrf": token}, follow_redirects=True).get_data(as_text=True)
    assert "is onsite" in html
    with app.app_context():                                                      # she leaves for good
        db = get_db()
        db.execute("UPDATE punches SET ts = '2026-01-01T08:00:00'")
        db.commit()
    assert anon.post("/api/scan", json={"uid": "I1"}).json["status"] == "out"
    assert "Give a reason" in client.post("/admin/employees/1", data={"action": "archive", "csrf": token},
                                          follow_redirects=True).get_data(as_text=True)
    html = client.post("/admin/employees/1", data={"action": "archive", "archive_reason": "Released",
                                                   "csrf": token}, follow_redirects=True).get_data(as_text=True)
    assert "Archived Ivy" in html and "Archived Record" in html and "Released" in html

    # her badge no longer scans, and is free for someone new
    assert anon.post("/api/scan", json={"uid": "I1"}).json["status"] == "unknown"
    assert anon.post("/api/scan", json={"uid": "ARCHIVED-1"}).json["status"] == "unknown"
    client.post("/admin/employees", data={"name": "Max", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})
    # out of the day-to-day lists, but every record is kept and searchable
    html = client.get("/admin/residents").get_data(as_text=True)
    assert "Max" in html and "Ivy" not in html
    html = client.get("/admin/residents?archived=1").get_data(as_text=True)
    assert "Ivy" in html and "Max" not in html and "(Released)" in html
    assert "Ivy" in client.get("/admin/logs?employee=1&start=&end=").get_data(as_text=True)
    assert "Offsite Now (0)" in client.get("/eta").get_data(as_text=True)        # never shown as overdue
    assert client.post("/admin/employees/1", data={"action": "save", "name": "X", "tag_uid": "Z9",
                                                   "category": "in_house_resident", "csrf": token},
                       follow_redirects=True).status_code == 200
    with app.app_context():
        row = get_db().execute("SELECT * FROM employees WHERE id = 1").fetchone()
        assert row["name"] == "Ivy" and row["archived_tag"] == "I1" and not row["active"]
        actions = [r[0] for r in get_db().execute("SELECT action FROM audit_log WHERE entity_id = '1'")]
        assert "employee_archived" in actions

    # restore: her old badge is Max's now, so she needs a new one
    html = client.post("/admin/employees/1", data={"action": "restore", "csrf": token},
                       follow_redirects=True).get_data(as_text=True)
    assert "Restored Ivy" in html and "now belongs to Max" in html
    client.post("/admin/employees/1", data={"action": "save", "name": "Ivy", "tag_uid": "I2", "active": "1",
                                            "category": "in_house_resident", "csrf": token})
    with app.app_context():
        get_db().execute("UPDATE punches SET ts = '2026-01-01T09:00:00' WHERE direction = 'OUT'")
        get_db().commit()
    assert anon.post("/api/scan", json={"uid": "I2"}).json["status"] == "in"


def test_transfer_between_sites(client, app):
    token = login(client)
    client.post("/admin/locations", data={"name": "Downtown", "code": "downtown", "csrf": token})
    client.post("/admin/employees", data={"name": "Rex", "tag_uid": "R1", "category": "in_house_resident",
                                          "location_id": 1, "csrf": token})
    anon = app.test_client()
    anon.post("/api/scan", json={"uid": "R1", "site": "main"})
    # the edit form can't move someone; only a transfer can
    client.post("/admin/employees/1", data={"action": "save", "name": "Rex", "tag_uid": "R1", "active": "1",
                                            "category": "in_house_resident", "location_id": 2, "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT location_id FROM employees WHERE id = 1").fetchone()[0] == 1
    assert "Give a reason" in client.post("/admin/employees/1", data={"action": "transfer", "to_site": 2,
                                                                      "csrf": token},
                                          follow_redirects=True).get_data(as_text=True)
    html = client.post("/admin/employees/1", data={"action": "transfer", "to_site": 2, "transfer_reason": "Bed space",
                                                   "csrf": token}, follow_redirects=True).get_data(as_text=True)
    assert "Transferred Rex to Downtown" in html and "Site History" in html and "Bed space" in html
    assert "already at Downtown" in client.post("/admin/employees/1", data={"action": "transfer", "to_site": 2,
                                                                            "transfer_reason": "x", "csrf": token},
                                                follow_redirects=True).get_data(as_text=True)
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT location_id FROM employees WHERE id = 1").fetchone()[0] == 2
        assert db.execute("SELECT location_id FROM punches").fetchone()[0] == 1          # past scan stays at Main
        t = db.execute("SELECT * FROM site_transfers").fetchone()
        assert (t["from_location_id"], t["to_location_id"], t["reason"]) == (1, 2, "Bed space")


def test_call_log(client, app):
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident"),
                           ("Cal", "C1", "administrative")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    client.post("/admin/employees/3", data={"action": "set_login", "username": "cal",
                                           "password": STAFF_PW, "csrf": token})
    staff, _ = staff_login(app, "cal", STAFF_PW)
    st = csrf_from(staff, "/accountability/calls")
    assert "Call Log" in staff.get("/accountability").get_data(as_text=True)

    staff.post("/accountability/calls", data={"employee_id": 2, "date": "2026-11-21", "time": "09:05",
                                              "purpose": "Employment verification", "phone": "555-0100",
                                              "contact": "J. Smith", "result": "VERIFIED", "note": "on shift", "csrf": st})
    staff.post("/accountability/calls", data={"employee_id": 1, "date": "2026-11-21", "time": "10:00",
                                              "purpose": "Whereabouts check", "result": "VERIFIED", "csrf": st})
    # rejected: a staff member as subject, a bad time, an unknown purpose or result
    for bad in [{"employee_id": 3}, {"time": "9am"}, {"purpose": "Gossip"}, {"result": "FOUND"}, {"result": ""}]:
        staff.post("/accountability/calls", data={"employee_id": 1, "date": "2026-11-21", "time": "11:00",
                                                  "purpose": "Whereabouts check", "result": "VERIFIED", "csrf": st,
                                                  **bad})
    with app.app_context():
        rows = [dict(r) for r in get_db().execute("SELECT * FROM call_log ORDER BY id")]
    assert len(rows) == 2
    assert (rows[0]["phone"], rows[0]["contact"], rows[0]["result"], rows[0]["created_by"]) == \
        ("555-0100", "J. Smith", "VERIFIED", "Cal")
    assert rows[1]["result"] == "VERIFIED"

    r = staff.post("/accountability/calls/2/result", data={"result": "UNVERIFIED", "csrf": st},
                   headers={"X-Requested-With": "fetch"})
    assert r.json["ok"] and r.json["by"] == "Cal"
    assert staff.post("/accountability/calls/2/result", data={"result": "CLEAR", "csrf": st}).status_code == 400
    assert staff.post("/accountability/calls/2/result", data={"result": "", "csrf": st}).status_code == 400
    assert "No Result Yet" not in staff.get("/accountability/calls").get_data(as_text=True)
    html = staff.get("/accountability/calls?start=2026-11-01&end=2026-11-30").get_data(as_text=True)
    assert "J. Smith" in html and "Employment verification" in html and "Export CSV" not in html
    html = staff.get("/accountability/calls?start=2026-11-01&end=2026-11-30&result=UNVERIFIED").get_data(as_text=True)
    assert "<td>Ivy</td>" in html and "<td>Hal</td>" not in html

    # staff can't void; the admin can, with a reason, and the call stays on record
    staff.post("/accountability/calls/1/void", data={"reason": "x", "csrf": st})
    client.post("/accountability/calls/1/void", data={"reason": "", "csrf": token})
    client.post("/accountability/calls/1/void", data={"reason": "Wrong resident", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT voided_by, void_reason FROM call_log WHERE id = 1").fetchone()[:] == \
            ("Pat Boss", "Wrong resident")
    csv_text = client.get("/admin/calls.csv").get_data(as_text=True)
    assert "Hal,Home Detention Residents,Main Site,11/21/2026 09:05,555-0100,J. Smith,Employment verification,Verified" in csv_text
    # calls show in the Log Book timeline and the resident report like Secondary Log entries did
    assert "Official Call" in client.get("/reports/residents/1?start=2026-11-01&end=2026-11-30").get_data(as_text=True)
    assert app.test_client().get("/accountability/calls").status_code == 302


def test_official_calls_move_from_secondary_log(app, tmp_path):
    with app.app_context():
        db = get_db()
        db.execute("INSERT INTO employees (name, tag_uid, category, created_at) VALUES "
                   "('Ivy', 'I1', 'in_house_resident', '2026-01-01T00:00:00')")
        db.execute("""INSERT INTO secondary_log (employee_id, kind, ts, result, note, created_by, created_at)
                      VALUES (1, 'official_call', '2026-11-21T09:05:00', 'VERIFIED', 'called work', 'Cal',
                              '2026-11-21T09:06:00'), (1, 'pat_down', '2026-11-21T09:10:00', 'CLEAR', '', 'Cal',
                              '2026-11-21T09:10:00')""")
        db.commit()
    again = create_app({"TESTING": True, "DATABASE": app.config["DATABASE"], "SECRET_KEY": "test",
                        "ADMIN_PASSWORD": "pw", "FORCE_PASSWORD_CHANGE": False})    # restart: the move runs
    create_app({"TESTING": True, "DATABASE": app.config["DATABASE"], "SECRET_KEY": "test",
                "ADMIN_PASSWORD": "pw", "FORCE_PASSWORD_CHANGE": False})            # and only once
    with again.app_context():
        db = get_db()
        assert [r[0] for r in db.execute("SELECT kind FROM secondary_log")] == ["pat_down"]
        calls = [dict(r) for r in db.execute("SELECT * FROM call_log")]
        assert len(calls) == 1 and calls[0]["note"] == "called work" and calls[0]["result"] == "VERIFIED"
        assert calls[0]["created_by"] == "Cal" and calls[0]["moved_from_secondary"] == 1
        moved = db.execute("SELECT actor_name, details FROM audit_log WHERE action = 'call_moved_from_secondary'").fetchall()
        assert len(moved) == 1 and '"secondary_log_id": 1' in moved[0]["details"]


def test_kiosk_return_after_idle(client, app, tmp_path):
    kiosk = client.get("/").get_data(as_text=True)
    assert 'class="kiosk"' in kiosk and "kiosk-return.js" in kiosk          # the kiosk marks its tab
    page = client.get("/admin/login").get_data(as_text=True)
    assert 'data-kiosk-idle="120"' in page and "kiosk-return.js" in page
    off = create_app({"TESTING": True, "DATABASE": str(tmp_path / "off.db"), "SECRET_KEY": "x",
                      "ADMIN_PASSWORD": "pw", "KIOSK_IDLE_SECONDS": 0})
    assert 'data-kiosk-idle="0"' in off.test_client().get("/admin/login").get_data(as_text=True)
    js = client.get("/static/kiosk-return.js").get_data(as_text=True)
    assert "sessionStorage" in js and "window.top !== window" in js


def test_staff_log_includes_searches(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "csrf": token})
    client.post("/api/scan", json={"uid": "I1"})
    from timeclock.db import now as real_now
    t = real_now()
    client.post("/secondary", data={"employee_id": 1, "kind": "pat_down", "result": "FOUND", "note": "lighter",
                                    "contraband_stored": "Locker 1",
                                    "date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), "csrf": token})
    get = lambda q="": client.get("/staff" + q).get_data(as_text=True)
    html = get()
    assert "Entries (2)" in html and "lighter" in html and 'form="tests-1"' in html and 'form="sec-1"' in html
    assert "/secondary/1/void" in html and ">UA/BA</a>" not in html
    assert "Entries (1)" in get("?type=scan") and "lighter" not in get("?type=scan")
    assert "Entries (1)" in get("?type=pat_down") and "lighter" in get("?type=pat_down")
    assert "lighter" not in get("?results=positive") and "lighter" not in get("?category=home_detention_resident")
    r = client.get("/secondary?kind=pat_down")
    assert r.status_code == 302 and r.headers["Location"].endswith("/staff?type=pat_down")


def test_in_house_call_log(client, app):
    from timeclock.db import now as real_now
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Hank", "H1", "home_detention_resident")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    t = real_now() - timedelta(minutes=1)
    when = {"date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), "csrf": token}
    url = "/accountability/calls/in-house"
    for emp in (1, 2):
        client.post("/accountability/calls", data={**when, "employee_id": emp, "purpose": "Whereabouts check",
                                                   "result": "VERIFIED", "contact": f"Contact {emp}"})
    r = client.post("/accountability/home-detention", data={
        **when, "log": "in_house", "kind": "check_in", "employee_id": 1, "method": "In-person visit",
        "contact_result": "REACHED", "location": "Job site", "location_result": "VERIFIED"})
    assert r.headers["Location"].endswith(url)
    # only In House Residents in this log, and only Home Detention Residents from the main form
    bad = dict(kind="call_in", method="Video call", location_result="VERIFIED")
    r = client.post("/accountability/home-detention", data={**when, **bad, "log": "in_house", "employee_id": 2},
                    follow_redirects=True)
    assert "Pick an In House Resident." in r.get_data(as_text=True)
    client.post("/accountability/home-detention", data={**when, **bad, "employee_id": 1})
    html = client.get("/accountability/calls").get_data(as_text=True)
    assert "Ivy (In House Residents)" in html.split('id="hd-add"')[1].split("</form>")[0]
    html = client.get(url).get_data(as_text=True)
    assert "<h1>In House Call Log" in html and "Calls (2)" in html
    assert "Job site" in html and "Contact 1" in html and "Contact 2" not in html and "<td>Hank</td>" not in html
    assert "Last Contact" not in html
    assert "Calls (3)" in client.get("/accountability/calls").get_data(as_text=True)      # everyone's calls
    assert "Hank" not in client.get("/admin/calls.csv?category=in_house_resident").get_data(as_text=True)
    r = client.post("/accountability/calls", data={**when, "log": "in_house", "employee_id": 1,
                                                   "purpose": "Other", "result": "UNVERIFIED"})
    assert r.headers["Location"].endswith(url)
    assert app.test_client().get(url).status_code == 302


def test_check_ins_tick_successful_or_unsuccessful_for_every_resident(client, app):
    from timeclock.db import now as real_now
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Hank", "H1", "home_detention_resident"),
                           ("Sue", "S1", "security_monitor")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    t = real_now() - timedelta(minutes=1)
    check = {"date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), "csrf": token, "kind": "check_in",
             "method": "Phone call to resident"}

    def post(**kw):
        return client.post("/accountability/home-detention", data={**check, **kw}, follow_redirects=True).get_data(as_text=True)

    form = client.get("/accountability/calls").get_data(as_text=True).split('id="hd-add"')[1].split("</form>")[0]
    assert "Successful call" in form and "Unsuccessful call" in form and "Ivy" in form and "Hank" in form
    assert "Tick Successful call or Unsuccessful call." in post(employee_id=1, location_result="VERIFIED")
    assert "Pick an In House or Home Detention Resident." in post(employee_id=3, contact_result="NO_CONTACT")
    assert "logged for Ivy" in post(employee_id=1, contact_result="REACHED", location_result="VERIFIED")
    html = post(employee_id=2, contact_result="NO_CONTACT")
    assert "logged for Hank" in html and "Last check: unsuccessful call" in html
    ticked = lambda label, name: re.search(rf'checked\s+aria-label="{label} for {name}"', html) is not None
    assert ticked("Successful call", "Ivy") and not ticked("Unsuccessful call", "Ivy")
    assert ticked("Unsuccessful call", "Hank") and not ticked("Successful call", "Hank")
    csv_text = client.get("/admin/calls.csv").get_data(as_text=True)
    assert ",Successful call," in csv_text and ",Unsuccessful call," in csv_text


def test_scans_only_from_approved_kiosks(client, app):
    token = login(client)
    for name, uid in [("Ivy", "IVY1"), ("Hal", "HAL1")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": "in_house_resident", "csrf": token})
    client.post("/admin/locations", data={"name": "North", "code": "north", "csrf": token})
    with app.app_context():
        main = get_db().execute("SELECT code FROM locations WHERE id = 1").fetchone()[0]
    assert "No kiosk is approved yet" in client.get("/admin").get_data(as_text=True)
    phone, kiosk = app.test_client(), app.test_client()
    assert phone.post("/admin/kiosks", data={"name": "Mine", "location_id": 1}).status_code in (302, 400)   # admins only
    assert phone.get("/admin/kiosks").status_code == 302
    r = phone.post("/api/scan", json={"uid": "HAL1"})
    assert r.status_code == 200                                       # not limited until a kiosk is approved

    # the admin approves the kiosk's browser
    with kiosk.session_transaction() as s, client.session_transaction() as mine:
        s.update(mine)
    r = kiosk.post("/admin/kiosks", data={"name": "Front Desk", "location_id": 1, "csrf": token})
    cookie = r.headers["Set-Cookie"] if "kiosk_device" in r.headers["Set-Cookie"] else " ".join(r.headers.getlist("Set-Cookie"))
    assert "kiosk_device=" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    device = kiosk.get_cookie("kiosk_device").value
    with app.app_context():
        assert device not in str([tuple(x) for x in get_db().execute("SELECT * FROM kiosk_devices")])     # only its hash
    with kiosk.session_transaction() as s:
        s.clear()
    assert "No kiosk is approved yet" not in client.get("/admin").get_data(as_text=True)

    # it works there, signed out; nowhere else, not even for a signed-in admin
    r = kiosk.post("/api/scan", json={"uid": "IVY1", "site": main})
    assert r.status_code == 200 and r.json["status"] == "in"
    assert kiosk.post("/api/scan", json={"uid": "IVY1"}).json["site"] == "Main Site"
    assert kiosk.post("/api/scan", json={"uid": "IVY1", "site": "north"}).status_code == 401
    for c in (phone, client):
        r = c.post("/api/scan", json={"uid": "IVY1", "site": main})
        assert r.status_code == 401 and "name" not in r.json
    phone.set_cookie("kiosk_device", "guess")
    assert phone.post("/api/scan", json={"uid": "IVY1"}).status_code == 401
    html = phone.get("/kiosk/" + main).get_data(as_text=True)
    assert "Scanning Is Off Here" in html and 'id="typed-uid"' not in html
    # names show on the kiosk, for its own site only, and nowhere else
    assert [p["name"] for p in kiosk.get("/api/present?site=" + main).json] == ["Hal", "Ivy"]
    assert kiosk.get("/api/present").json == kiosk.get("/api/present?site=" + main).json
    assert kiosk.get("/api/present?site=north").status_code == 403
    assert phone.get("/api/present?site=" + main).status_code == phone.get("/api/present").status_code == 403
    html = kiosk.get("/").get_data(as_text=True)                       # goes straight to its own site
    assert "window.CAN_SCAN = true" in html and 'id="typed-uid"' in html     # a badge number can be typed there

    # removing it stops it, and doesn't open scans up again
    client.post("/admin/kiosks/1/remove", data={"csrf": token})
    assert kiosk.post("/api/scan", json={"uid": "IVY1"}).status_code == 401
    assert phone.post("/api/scan", json={"uid": "IVY1"}).status_code == 401
    with app.app_context():
        acts = [x[0] for x in get_db().execute("SELECT action FROM audit_log")]
    assert "kiosk_approved" in acts and "kiosk_removed" in acts


def test_scan_key_is_not_on_the_kiosk_page(client, app):
    app.config["SCAN_API_KEY"] = "s3cret-key"
    html = client.get("/").get_data(as_text=True)
    assert "s3cret-key" not in html and "window.CAN_SCAN = false" in html


def test_health_record_views_are_logged(client, app):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})
    client.post("/api/scan", json={"uid": "I1"})
    pages = {"/staff": "tests_viewed", "/admin/logs": "tests_viewed", "/logbook": "tests_viewed",
             "/checkin/1": "tests_viewed", "/medications": "med_viewed", "/medications/log": "med_viewed",
             "/medications/log/counts": "med_viewed"}

    def count(action):
        with app.app_context():
            return get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action = ? AND actor_name = 'Pat Boss'",
                                    (action,)).fetchone()[0]
    for path, action in pages.items():
        before = count(action)
        assert client.get(path).status_code == 200, path
        assert count(action) == before + 1, path
        client.get(path, headers={"X-Live-Refresh": "1"})            # an open page redrawing itself
        assert count(action) == before + 1, path
    assert "BA/UA results viewed" in client.get("/admin/audit").get_data(as_text=True)
    with app.test_request_context():
        from timeclock.security import verify_chain
        assert verify_chain()[0]


# ---------------------------------------------------------------- beds, rosters and visitors

def _house(client, *names):
    """Sign in, add In House Residents (ids from 1) and a two-bed and a one-bed room. Returns the token."""
    token = login(client)
    for i, name in enumerate(names):
        client.post("/admin/employees", data={"name": name, "tag_uid": f"R{i}", "category": "in_house_resident",
                                              "csrf": token})
    for room, beds, iso in (("Room 10", 2, ""), ("Room 2", 1, "1")):
        client.post("/accountability/beds/rooms", data={"action": "add_room", "name": room, "beds": beds,
                                                        "isolation": iso, "csrf": token})
    return token


def _move(client, token, emp, bed="", expect="", confirm=""):
    return client.post("/accountability/beds/move", data={"employee_id": emp, "bed_id": bed, "expect": expect,
                                                          "confirm": confirm, "csrf": token})


def _beds_of(app):
    with app.app_context():
        return {r["employee_id"]: r["bed_id"] for r in get_db().execute(
            "SELECT * FROM bed_assignments WHERE ended_at IS NULL")}


def test_bed_assignments(client, app):
    token = _house(client, "Ann", "Bob", "Cy")                       # Room 10: beds 1, 2. Room 2: bed 3.
    assert client.post("/accountability/beds/move", data={"employee_id": 1, "bed_id": 1}).status_code == 400   # CSRF
    assert _move(client, token, 1, 1).json == {"ok": True}
    assert _move(client, token, 2, 2).json == {"ok": True}
    assert _beds_of(app) == {1: 1, 2: 2}
    # A taken bed: refused if the browser didn't know, then swapped once confirmed.
    assert "just changed" in _move(client, token, 1, 2).json["error"]
    r = _move(client, token, 1, 2, expect="2")
    assert r.status_code == 409 and "Bob is in that bed" in r.json["confirm"][0] and _beds_of(app) == {1: 1, 2: 2}
    assert _move(client, token, 1, 2, expect="2", confirm="1").json == {"ok": True}
    assert _beds_of(app) == {1: 2, 2: 1}
    # Someone without a bed takes one: the other person is left without.
    assert "no bed" in _move(client, token, 3, 1, expect="2").json["confirm"][0]
    _move(client, token, 3, 1, expect="2", confirm="1")
    assert _beds_of(app) == {1: 2, 3: 1}
    # Out of bed again, and the history is kept.
    _move(client, token, 3)
    html = client.get("/accountability/beds").get_data(as_text=True)
    assert "No Bed Assigned (2)" in html and "Recent Bed Assignments" in html
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM bed_assignments").fetchone()[0] == 5
    # A resident who leaves gives up their bed without anyone remembering to.
    client.post("/admin/employees/1", data={"action": "archive", "archive_reason": "Released", "csrf": token})
    client.get("/accountability/beds")
    assert _beds_of(app) == {}
    assert _move(client, token, 1, 1).status_code == 400


def test_rooms_set_up(client, app):
    token = _house(client, "Ann")
    _move(client, token, 1, 1)

    def post(**data):
        return client.post("/accountability/beds/rooms", data={"csrf": token, **data},
                           follow_redirects=True).get_data(as_text=True)
    assert "already a room" in post(action="add_room", name="room 10", beds=1)
    assert "1 to 40 beds" in post(action="add_room", name="Hall", beds=400)
    assert "Move everyone out" in post(action="remove_room", room_id=1)
    assert "Move the resident out" in post(action="remove_bed", room_id=1, bed_id=1)
    assert "Move the resident out" in post(action="edit_bed", room_id=1, bed_id=1, label="A", out_of_service="Broken")
    post(action="edit_bed", room_id=1, bed_id=2, label="B", out_of_service="Broken frame")
    assert "out of service" in _move(client, token, 1, 2).json["error"]
    post(action="remove_room", room_id=2)
    html = client.get("/accountability/beds").get_data(as_text=True)
    assert "Room 2" not in html and "Broken frame" in html
    # Monitors can move people but not change the rooms; other sites' rooms are out of reach.
    client.post("/admin/employees", data={"name": "Sue", "tag_uid": "S1", "category": "security_monitor", "csrf": token})
    client.post("/admin/employees/2", data={"action": "set_login", "username": "sue", "password": STAFF_PW, "csrf": token})
    c, _ = staff_login(app, "sue", STAFF_PW)
    assert c.get("/accountability/beds").status_code == 200 and c.get("/accountability/beds/rooms").status_code == 403
    assert _move(c, csrf_from(c, "/accountability/visitors"), 1).json == {"ok": True}
    client.post("/admin/locations", data={"name": "Annex", "code": "annex", "active": "1", "csrf": token})
    client.post("/admin/employees", data={"name": "Zed", "tag_uid": "Z1", "category": "in_house_resident",
                                          "location_id": 2, "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT location_id FROM employees WHERE name = 'Zed'").fetchone()[0] == 2
    assert _move(c, csrf_from(c, "/accountability/visitors"), 3).status_code == 404
    assert c.get("/accountability/beds?site=2").get_data(as_text=True).count("Zed") == 0
    assert _move(client, token, 3, 1).status_code == 400             # a bed at another site


def test_isolation_flags(client, app):
    token = _house(client, "Ann", "Bob")
    _move(client, token, 1, 1)
    client.post("/accountability/beds/flags", data={"employee_id": 2, "kind": "QUARANTINE", "reason": "Flu symptoms",
                                                    "review_on": "2030-01-01", "csrf": token})
    # Into a shared room: a warning, recorded when overridden. Into the isolation room: none.
    r = _move(client, token, 2, 2)
    assert r.status_code == 409 and "Ann in Room 10 is not" in r.json["confirm"][0]
    assert _move(client, token, 2, 3).json == {"ok": True}
    assert "set aside for isolation" not in _move(client, token, 2, 2).get_data(as_text=True)
    _move(client, token, 2, 2, confirm="1")
    html = client.get("/accountability/beds").get_data(as_text=True)
    assert "Check Who Shares This Room" in html and "Flu symptoms" in html
    with app.app_context():
        acts = [(r["action"], r["details"]) for r in get_db().execute("SELECT * FROM audit_log")]
    assert any(a == "bed_assigned" and "confirmed" in d for a, d in acts)
    assert any(a == "isolation_viewed" for a, _ in acts)
    assert not any("Flu" in d for _, d in acts)                      # the reason isn't copied into the audit log
    # Rosters and the count sheet show the flag, never the reason.
    for path in ("/accountability/roster/fire", "/accountability/roster/count", "/accountability/roster/day",
                 "/accountability/count?site=1"):
        page = client.get(path).get_data(as_text=True)
        assert "quarantine" in page.lower() and "Flu" not in page, path
    # A second flag is refused; ending one needs a reason.
    client.post("/accountability/beds/flags", data={"employee_id": 2, "kind": "ISOLATION", "reason": "x", "csrf": token})
    client.post("/accountability/beds/flags/1/end", data={"note": "", "csrf": token})
    assert "Flu symptoms" in client.get("/accountability/beds").get_data(as_text=True)
    client.post("/accountability/beds/flags/1/end", data={"note": "Cleared by the nurse", "csrf": token})
    assert "Nobody is in isolation" in client.get("/accountability/beds").get_data(as_text=True)


def test_printable_rosters(client, app):
    token = _house(client, "Ann", "Bob", "Cy")
    client.post("/admin/employees", data={"name": "Sue", "tag_uid": "S1", "category": "security_monitor", "csrf": token})
    for uid in ("R0", "R1", "S1"):
        client.post("/api/scan", json={"uid": uid})
    client.post("/admin/punches", data={"employee_id": 2, "direction": "OUT", "ts": "2099-01-01T10:00", "csrf": token})
    _move(client, token, 1, 1)
    _move(client, token, 3, 3, confirm="1")
    client.post("/accountability/visitors", data={"visitor": "Dee Visitor", "employee_id": 1, "type": "Family",
                "id_type": "State ID", "date": "2026-01-01", "time": "10:00", "csrf": token})
    fire = client.get("/accountability/roster/fire?print=1").get_data(as_text=True)
    assert "Expected In The Building: 4" in fire                     # Ann, Cy (never scanned), Sue, the visitor
    assert "Dee Visitor" in fire and "Sue" in fire and "window.print()" in fire
    assert "Bob" in fire.split("Not In The Building (1)")[1]
    count = client.get("/accountability/roster/count").get_data(as_text=True)
    assert count.index("Cy") < count.index("Ann") < count.index("Bob")        # Room 2, Room 10, no bed
    assert "08:00" in client.get("/accountability/roster/day").get_data(as_text=True)
    assert client.get("/accountability/roster/nope").status_code == 404
    assert app.test_client().get("/accountability/roster/fire").status_code == 302


def test_visitor_log(client, app):
    token = _house(client, "Ann")
    client.post("/admin/employees", data={"name": "Hal", "tag_uid": "H1", "category": "home_detention_resident",
                                          "csrf": token})
    good = {"visitor": "Dee  Visitor", "employee_id": 1, "type": "Family", "id_type": "State ID", "date": "2026-01-01",
            "time": "10:00", "note": "=1+1", "csrf": token}

    def add(**change):
        return client.post("/accountability/visitors", data={**good, **change}, follow_redirects=True).get_data(as_text=True)
    assert "Choose the In House Resident" in add(employee_id=2)      # In House Residents only
    assert "ID you checked" in add(id_type="")
    assert "in the future" in add(date="2099-01-01")
    page = add(visitor=" ")
    assert "full name" in page and "=1+1" in page                    # what was typed isn't lost
    assert "signed in to see Ann" in add() and "Here Now (1)" in client.get("/accountability/visitors").get_data(as_text=True)
    assert "already signed in" in add()

    def out(**data):
        return client.post("/accountability/visitors/1/out", data={"csrf": token, **data},
                           follow_redirects=True).get_data(as_text=True)
    assert "between when they arrived" in out(date="2026-01-01", time="09:00")
    assert "Dee Visitor signed out" in out(date="2026-01-01", time="11:00")
    assert "already signed out" in out()
    html = client.get("/accountability/visitors?q=dee").get_data(as_text=True)
    assert "Here Now (0)" in html and "Visits (1)" in html
    # In isolation: the visit has to be confirmed.
    client.post("/accountability/beds/flags", data={"employee_id": 1, "kind": "ISOLATION", "reason": "x", "csrf": token})
    assert "is in isolation" in add()
    assert "signed in to see Ann" in add(isolation_ok="1")
    # Voiding keeps it on record; the export is safe to open in a spreadsheet.
    client.post("/accountability/visitors/2/void", data={"reason": "Wrong person", "csrf": token})
    assert "Here Now (0)" in client.get("/accountability/visitors").get_data(as_text=True)
    csv_text = client.get("/admin/visitors.csv?q=dee").get_data(as_text=True)
    assert "Wrong person" in csv_text and "'=1+1" in csv_text
    anon = app.test_client()
    assert anon.get("/accountability/visitors").status_code == 302 and anon.get("/admin/visitors.csv").status_code == 302


def test_one_sign_in_page_for_admins_and_staff(client, app):
    token = _acct_setup(client, app, "")                                  # admin "boss"; staff "sue" and "cal"

    def sign_in(username, password, next_=""):
        c = app.test_client()
        url = "/login" + (f"?next={next_}" if next_ else "")
        t = csrf_from(c, url)
        return c, c.post(url, data={"username": username, "password": password, "accept": "1", "csrf": t})

    page = app.test_client().get("/login").get_data(as_text=True)
    assert "<h1>Sign In</h1>" in page and "Case Managers" in page
    # the old addresses show the same page
    assert "<h1>Sign In</h1>" in app.test_client().get("/staff/login").get_data(as_text=True)
    assert "<h1>Sign In</h1>" in app.test_client().get("/admin/login").get_data(as_text=True)

    # each account lands on its own start page
    admin, r = sign_in("boss", ADMIN_PW)
    assert r.headers["Location"].endswith("/admin")
    staff, r = sign_in("SUE", STAFF_PW)                                    # usernames ignore case
    assert r.headers["Location"].endswith("/staff")
    assert staff.get("/admin").status_code == 302                         # staff can't open admin pages
    _, r = sign_in("sue", STAFF_PW, next_="/movement/travel")
    assert r.headers["Location"].endswith("/movement/travel")
    _, r = sign_in("sue", "wrong-password")
    assert "Wrong username or password" in r.get_data(as_text=True)

    # signing in as someone else replaces the earlier account on that browser
    t = csrf_from(admin, "/login")
    admin.post("/login", data={"username": "sue", "password": STAFF_PW, "accept": "1", "csrf": t})
    assert admin.get("/admin").status_code == 302

    # a username can't be used for both an admin and a staff login
    r = client.post("/admin/users", data={"name": "Sue Two", "username": "Sue", "password": "Another-long-pass-77",
                                          "csrf": token}, follow_redirects=True)
    assert "already taken" in r.get_data(as_text=True)
    r = client.post("/admin/employees/5", data={"action": "set_login", "username": "boss", "password": STAFF_PW,
                                                "csrf": token}, follow_redirects=True)
    assert "already taken" in r.get_data(as_text=True)

    # an older database with the same username on both: each password signs into its own account
    with app.app_context():
        get_db().execute("UPDATE employees SET username = 'boss' WHERE id = 5")   # Cal
        get_db().commit()
    _, r = sign_in("boss", ADMIN_PW)
    assert r.headers["Location"].endswith("/admin")
    _, r = sign_in("boss", STAFF_PW)
    assert r.headers["Location"].endswith("/staff")

    # signing out returns to the sign-in page
    t = csrf_from(staff, "/staff")
    assert staff.post("/staff/logout", data={"csrf": t}).headers["Location"].endswith("/login")


def test_badge_sign_in_on_approved_kiosk(client, app):
    token = _acct_setup(client, app, "")                    # Ivy=1 resident, Sue=4 monitor (S1), Cal=5 case manager (C1)

    def badge(c, uid, next_=""):
        url = "/login" + (f"?next={next_}" if next_ else "")
        t = csrf_from(c, url)
        return c.post(url, data={"badge": uid, "csrf": t})

    # not an approved kiosk: no badge box, and a badge is refused
    phone = app.test_client()
    assert 'name="badge"' not in phone.get("/login").get_data(as_text=True)
    assert "only works on an approved kiosk" in badge(phone, "S1").get_data(as_text=True)
    assert phone.get("/staff").status_code == 302

    # approve a kiosk: the admin signs in on it, approves it, signs out
    kiosk = app.test_client()
    login(kiosk)
    t = csrf_from(kiosk, "/admin/kiosks")
    kiosk.post("/admin/kiosks", data={"name": "Front Desk", "location_id": 1, "csrf": t})
    t = csrf_from(kiosk, "/admin")
    kiosk.post("/admin/logout", data={"csrf": t})
    assert 'name="badge"' in kiosk.get("/login").get_data(as_text=True)

    # staff must have chosen their own password first (logins set by an admin are temporary)
    app.config["FORCE_PASSWORD_CHANGE"] = True
    assert "once to choose a new password" in badge(kiosk, "S1").get_data(as_text=True)
    with app.app_context():
        get_db().execute("UPDATE employees SET must_change_password = 0")
        get_db().commit()

    # residents and unknown badges can't sign in
    assert "Badge sign-in is for Administrative" in badge(kiosk, "I1").get_data(as_text=True)
    assert "registered to anyone" in badge(kiosk, "ZZZZ").get_data(as_text=True)

    # a staff badge signs in; badge numbers are matched however the reader formats them
    r = badge(kiosk, "s1")
    assert r.headers["Location"].endswith("/staff")
    assert "Sue" in kiosk.get("/staff").get_data(as_text=True)

    # another staff member's badge signs Sue out
    r = badge(kiosk, "C1", next_="/movement/travel")
    assert r.headers["Location"].endswith("/movement/travel")
    html = kiosk.get("/staff").get_data(as_text=True)
    assert "Sue was signed out" in html and "Cal" in html
    with app.app_context():
        rows = get_db().execute("SELECT action, actor_name, details FROM audit_log WHERE action IN ('login', 'logout') "
                                "ORDER BY id").fetchall()
    assert ("logout", "Sue") in [(r["action"], r["actor_name"]) for r in rows]
    assert any(r["action"] == "login" and r["actor_name"] == "Cal" and "Front Desk" in r["details"] for r in rows)

    # a password sign-in by someone else does the same
    t = csrf_from(kiosk, "/login")
    assert "is signed in on this device" in kiosk.get("/login").get_data(as_text=True)
    kiosk.post("/login", data={"username": "sue", "password": STAFF_PW, "accept": "1", "csrf": t})
    assert "Cal was signed out" in kiosk.get("/staff").get_data(as_text=True)

    # badge sign-ins time out sooner than password sign-ins
    badge(kiosk, "S1")
    with kiosk.session_transaction() as sess:
        assert sess.get("via_badge") is True
        sess["last_seen"] -= (app.config["BADGE_IDLE_MINUTES"] + 1) * 60
    assert kiosk.get("/staff").status_code == 302

    # a kiosk at another site doesn't accept this site's badges
    with app.app_context():
        get_db().execute("INSERT INTO locations (name, code, created_at) VALUES ('North', 'north', '2026-01-01T00:00:00')")
        get_db().execute("UPDATE employees SET location_id = 2 WHERE id = 4")
        get_db().commit()
    assert "belongs to someone at another site" in badge(kiosk, "S1").get_data(as_text=True)


def test_searched_by_contraband_location_and_ua_verification(client, app):
    token = _acct_setup(client, app, "")            # Ivy=1 resident, Sue=4 monitor (S1), Cal=5 case manager (C1)
    app.config["FORCE_PASSWORD_CHANGE"] = False
    sue, _ = staff_login(app, "sue", STAFF_PW)
    st = csrf_from(sue, "/staff")
    base = {"employee_id": 1, "date": "2026-12-01", "time": "18:20", "csrf": st}

    # the form offers the site's staff, with whoever is signed in ticked
    html = sue.get("/staff").get_data(as_text=True)
    assert 'name="searched_by" value="4"\n        checked' in html and "Where Was The Contraband Put?" in html

    # a vehicle search needs who searched it; found contraband needs where it was put
    html = sue.post("/secondary", data={**base, "kind": "vehicle_search", "result": "CLEAR"},
                    follow_redirects=True).get_data(as_text=True)
    assert "Searched By" in html
    html = sue.post("/secondary", data={**base, "kind": "vehicle_search", "result": "FOUND", "searched_by": [4, 5]},
                    follow_redirects=True).get_data(as_text=True)
    assert "enter where it was put" in html
    sue.post("/secondary", data={**base, "kind": "vehicle_search", "result": "FOUND", "searched_by": [4, 5],
                                 "contraband_stored": "Evidence locker 2, bag 1145", "note": "knife under seat"})
    sue.post("/secondary", data={**base, "kind": "bag_check"})       # no result yet
    with app.app_context():
        rows = [dict(r) for r in get_db().execute("SELECT * FROM secondary_log ORDER BY id")]
    assert len(rows) == 2
    assert rows[0]["searched_by"] == "Sue, Cal" and rows[0]["contraband_stored"] == "Evidence locker 2, bag 1145"
    assert rows[0]["contraband_by"] == "Sue" and rows[1]["searched_by"] is None
    html = sue.get("/staff?start=2026-12-01&end=2026-12-01").get_data(as_text=True)
    assert "Searched by Sue, Cal" in html and "Evidence locker 2, bag 1145" in html

    # a result changed to Contraband Found later is flagged until the location is filled in
    sue.post("/secondary/2/result", data={"result": "FOUND", "csrf": st})
    assert "Where was it put?" in sue.get("/staff?start=2026-12-01&end=2026-12-01").get_data(as_text=True)
    sue.post("/secondary/2/contraband", data={"contraband_stored": "Locker 3", "csrf": st})
    with app.app_context():
        assert get_db().execute("SELECT contraband_stored FROM secondary_log WHERE id = 2").fetchone()[0] == "Locker 3"
    assert "Enter where the contraband was put" in sue.post(
        "/secondary/1/contraband", data={"contraband_stored": "", "csrf": st}, follow_redirects=True).get_data(as_text=True)

    # UA: Sue records a positive UA; she can't verify her own result
    client.post("/api/scan", json={"uid": "I1"})
    sue.post("/punches/1/tests", data={"ba": "NEG", "ua": "POS", "csrf": st})
    page = sue.get("/checkin/1").get_data(as_text=True)
    assert "Needs second staff" in page and 'option value="">Me' not in page   # Sue can't pick herself
    html = sue.post("/punches/1/ua-verify", data={"csrf": st}, follow_redirects=True).get_data(as_text=True)
    assert "different staff member" in html
    # another staff member confirms with their password (a wrong one is refused and counts toward lockout)
    html = sue.post("/punches/1/ua-verify", data={"verifier_id": 5, "credential": "nope", "csrf": st},
                    follow_redirects=True).get_data(as_text=True)
    assert "match Cal" in html
    with app.app_context():
        assert get_db().execute("SELECT failed_attempts FROM employees WHERE id = 5").fetchone()[0] == 1
    # a badge only works on an approved kiosk
    html = sue.post("/punches/1/ua-verify", data={"verifier_id": 5, "credential": "C1", "csrf": st},
                    follow_redirects=True).get_data(as_text=True)
    assert "only work on an approved kiosk" in html
    sue.post("/punches/1/ua-verify", data={"verifier_id": 5, "credential": STAFF_PW, "csrf": st})
    with app.app_context():
        p = get_db().execute("SELECT * FROM punches WHERE id = 1").fetchone()
    assert p["ua_verified_by"] == "Cal" and p["ua_verified_how"] == "password" and p["ua_by_key"] == "staff:4"
    assert "Verified by Cal" in sue.get("/checkin/1").get_data(as_text=True)

    # changing the UA result clears the verification; Cal, signed in himself, verifies as "Me"
    sue.post("/punches/1/tests", data={"ba": "NEG", "ua": "NEG", "csrf": st})
    with app.app_context():
        assert get_db().execute("SELECT ua_verified_at FROM punches WHERE id = 1").fetchone()[0] is None
    cal, _ = staff_login(app, "cal", STAFF_PW)
    ct = csrf_from(cal, "/staff")
    assert 'option value="">Me (Cal)' in cal.get("/checkin/1").get_data(as_text=True)
    cal.post("/punches/1/ua-verify", data={"csrf": ct})
    with app.app_context():
        p = get_db().execute("SELECT * FROM punches WHERE id = 1").fetchone()
        acts = [r["action"] for r in get_db().execute("SELECT action FROM audit_log")]
    assert p["ua_verified_by"] == "Cal" and p["ua_verified_how"] == "signed in"
    assert acts.count("ua_verified") == 2 and "contraband_stored" in acts
    # CSV export carries the new search fields
    csv_text = client.get("/admin/secondary.csv").get_data(as_text=True)
    assert "Searched By" in csv_text and "Sue, Cal" in csv_text and "Evidence locker 2" in csv_text


def test_add_medication_from_edit_page(client, app):
    token = _acct_setup(client, app, "")
    # the resident's Edit page has the same Add Medication form, and comes back there
    page = client.get("/admin/employees/1").get_data(as_text=True)
    assert 'id="medications"' in page and 'name="back" value="edit"' in page and 'name="route"' in page
    assert 'id="medications"' not in client.get("/admin/employees/4").get_data(as_text=True)   # staff
    r = client.post("/medications/resident/1", data={**med_form(name="Zinc"), "back": "edit", "csrf": token})
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/employees/1#medications")
    with app.app_context():
        zinc = get_db().execute("SELECT id FROM medications WHERE name = 'Zinc'").fetchone()[0]
        assert get_db().execute("SELECT action FROM medication_history WHERE medication_id = ?", (zinc,)).fetchone()[0] == "added"


def test_staff_can_edit_residents(client, app):
    token = _acct_setup(client, app, "")                                # Ivy=1 resident, Sue=4 monitor, Cal=5 CM
    cal, _ = staff_login(app, "cal", STAFF_PW)
    sue, _ = staff_login(app, "sue", STAFF_PW)
    ct = csrf_from(cal, "/medications")
    page = cal.get("/admin/employees/1").get_data(as_text=True)
    assert 'id="medications"' in page and "Staff Log Login" not in page
    assert 'value="administrative"' not in page                          # only resident categories offered
    assert "Edit Resident" in cal.get("/medications/resident/1").get_data(as_text=True)
    assert sue.get("/admin/employees/1").status_code == 403            # Security Monitors can't
    assert cal.get("/admin/employees/4").status_code == 403            # staff records are admin-only
    assert app.test_client().get("/admin/employees/1").status_code == 302
    form = {"name": "Ivy Lane", "tag_uid": "I1", "category": "in_house_resident", "active": "on", "csrf": ct}
    r = cal.post("/admin/employees/1", data=form)
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/employees/1")
    cal.post("/admin/employees/1", data={**form, "category": "administrative"})          # can't make staff
    assert cal.post("/admin/employees/1", data={"action": "set_login", "username": "ivy",
                                                "password": STAFF_PW, "csrf": ct}).status_code == 403
    r = cal.post("/medications/resident/1", data={**med_form(name="Zinc"), "back": "edit", "csrf": ct})
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/employees/1#medications")
    with app.app_context():
        db = get_db()
        ivy = db.execute("SELECT * FROM employees WHERE id = 1").fetchone()
        assert (ivy["name"], ivy["category"], ivy["username"]) == ("Ivy Lane", "in_house_resident", None)
        row = db.execute("SELECT actor_name, details FROM audit_log WHERE action = 'employee_updated'").fetchone()
        assert row["actor_name"] == "Cal" and "Ivy Lane" in row["details"]


def test_head_count_time_can_be_changed(client, app):
    from datetime import timedelta
    from timeclock.db import now
    _acct_setup(client, app, "")
    sue, _ = staff_login(app, "sue", STAFF_PW)
    html = sue.get("/accountability/count?site=1").get_data(as_text=True)
    assert 'type="datetime-local" name="started_at"' in html
    st = csrf_from(sue, "/accountability")
    marks = {"site_id": 1, "s_1": "PRESENT", "s_2": "PRESENT", "csrf": st}
    t = lambda d: (now() + d).strftime("%Y-%m-%dT%H:%M")
    for bad, msg in [(t(timedelta(hours=1)), "be in the future"), (t(-timedelta(hours=13)), "more than 12 hours"),
                     ("yesterday", "24-hour time")]:
        page = sue.post("/accountability/count", data={**marks, "started_at": bad}).get_data(as_text=True)
        assert msg in page
    earlier = t(-timedelta(hours=2))
    r = sue.post("/accountability/count", data={**marks, "started_at": earlier})
    assert r.status_code == 302
    with app.app_context():
        c = get_db().execute("SELECT * FROM counts").fetchall()
        assert len(c) == 1 and c[0]["started_at"][:16] == earlier and c[0]["completed_at"][:16] != earlier
    view = sue.get(r.headers["Location"]).get_data(as_text=True)
    assert "Count time" in view and "saved" in view


def test_signing_out_ends_copied_sessions(client, app):
    login(client)
    copy = client.get_cookie("session").value
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/admin").get_data(as_text=True)).group(1)
    client.post("/admin/logout", data={"csrf": token})
    other = app.test_client()
    other.set_cookie("session", copy)                    # a copy of the signed-in cookie
    r = other.get("/admin")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_password_change_signs_out_other_devices(client, app):
    login(client)
    phone = app.test_client()
    login(phone)
    assert phone.get("/admin").status_code == 200
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/account/password").get_data(as_text=True)).group(1)
    new = "Granite-orchard-signal-9"
    r = client.post("/account/password", data={"current": ADMIN_PW, "password": new, "confirm": new, "csrf": token})
    assert r.status_code == 302
    assert client.get("/admin").status_code == 200        # this browser stays signed in
    assert phone.get("/admin").status_code == 302         # the other device has to sign in again


def test_cloudflare_visitor_address_in_audit_log(app, monkeypatch, tmp_path):
    monkeypatch.setenv("TRUST_PROXY", "1")
    proxied = create_app({"TESTING": True, "DATABASE": str(tmp_path / "p.db"), "SECRET_KEY": "test",
                          "ADMIN_PASSWORD": "pw", "FORCE_PASSWORD_CHANGE": False})
    c = proxied.test_client()
    html = c.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    c.post("/login", data={"username": "nobody", "password": "x", "accept": "1", "csrf": token},
           headers={"CF-Connecting-IP": "203.0.113.7"}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
    # Not believed from anywhere but this computer.
    c.post("/login", data={"username": "nobody2", "password": "x", "accept": "1", "csrf": token},
           headers={"CF-Connecting-IP": "203.0.113.8"}, environ_base={"REMOTE_ADDR": "198.51.100.4"})
    with proxied.app_context():
        ips = [r["ip"] for r in get_db().execute("SELECT ip FROM audit_log WHERE action = 'login_failed' ORDER BY id")]
    assert ips[0].startswith("203.0.113.7") and ips[1].startswith("198.51.100.4")


def test_data_folder_can_live_elsewhere(monkeypatch, tmp_path):
    folder = tmp_path / "SMonitor"
    monkeypatch.setenv("TIMECLOCK_INSTANCE", str(folder))
    monkeypatch.delenv("TIMECLOCK_DB", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    app = create_app({"TESTING": True})
    assert app.instance_path == str(folder)
    assert app.config["DATABASE"] == str(folder / "timeclock.db")
    assert (folder / "secret_key").exists() and (folder / "timeclock.db").exists()


def test_administrative_staff_add_employees_at_their_site(client, app):
    token = login(client)
    client.post("/admin/locations", data={"name": "Downtown", "code": "downtown", "csrf": token})
    for name, uid, cat, site in [("Ana", "A1", "administrative", 1), ("Cal", "C1", "administrative", 1),
                                 ("Dee", "D1", "in_house_resident", 2)]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat,
                                              "location_id": site, "csrf": token})
    for emp_id, user in [(1, "ana"), (2, "cal")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})

    ana, _ = staff_login(app, "ana", STAFF_PW)
    html = ana.get("/admin/employees").get_data(as_text=True)
    assert "Add Employee" in html and 'href="/admin/employees"' in html
    assert "Dee" not in html                       # another site's people stay hidden
    assert 'name="location_id"' not in html        # no site picker for staff
    t = csrf_from(ana, "/admin/employees")
    # a site picked on the form is ignored: staff always add to their own site
    ana.post("/admin/employees", data={"name": "Ned", "tag_uid": "N1", "category": "in_house_resident",
                                       "location_id": 2, "csrf": t})
    ana.post("/admin/employees", data={"name": "Sam", "tag_uid": "S9", "category": "security_monitor", "csrf": t})
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT location_id FROM employees WHERE name='Ned'").fetchone()[0] == 1
        assert db.execute("SELECT category FROM employees WHERE name='Sam'").fetchone()[0] == "security_monitor"
        assert db.execute("SELECT actor_type, actor_name FROM audit_log WHERE action='employee_created' "
                          "ORDER BY id DESC LIMIT 1").fetchone()[:] == ("staff", "Ana")
    # still can't give anyone a login or touch staff records
    ana.post("/admin/employees/5", data={"action": "set_login", "username": "sam", "password": STAFF_PW, "csrf": t})
    with app.app_context():
        assert get_db().execute("SELECT username FROM employees WHERE name='Sam'").fetchone()[0] is None
    assert ana.get("/admin/employees/2").status_code == 403
    assert ana.get("/admin").status_code == 302

    # Case Managers are in the same category now, so they can add people too
    cal, _ = staff_login(app, "cal", STAFF_PW)
    assert cal.get("/admin/employees").status_code == 200
    assert 'href="/admin/employees"' in cal.get("/staff").get_data(as_text=True)
    # signed out: sent to sign in
    assert app.test_client().get("/admin/employees").status_code == 302


def test_movement_plans_on_resident_edit_page(client, app):
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Ana", "A1", "administrative"),
                           ("Cal", "C1", "administrative")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    plan = {"plan_date": "2099-01-05", "depart_time": "08:00", "return_time": "17:00", "destination": "ABC Works",
            "purpose": "Employment", "status": "PENDING", "employee_id": 1, "back": "/admin/employees/1#movement",
            "csrf": token}

    # adding from the Edit page comes back to the Edit page
    r = client.post("/movement/new", data=plan)
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/employees/1#movement")
    html = client.get("/admin/employees/1").get_data(as_text=True)
    assert 'id="movement"' in html and "ABC Works" in html and "Add Movement Plan" in html
    assert 'action="/movement/1"' in html          # editable in place

    # editing from the Edit page comes back too, and is audited
    r = client.post("/movement/1", data={**plan, "status": "APPROVED", "return_time": "18:00"})
    assert r.headers["Location"].endswith("/admin/employees/1#movement")
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT status, return_time FROM movement_plans WHERE id=1").fetchone()[:] == ("APPROVED", "18:00")
        assert db.execute("SELECT COUNT(*) FROM audit_log WHERE action='plan_updated'").fetchone()[0] == 1
    # only paths on this site are followed
    assert client.post("/movement/1", data={**plan, "back": "//evil.example/x"}).headers["Location"].endswith("/movement/1")
    # a bad edit shows the full form, still set to come back to the Edit page
    html = client.post("/movement/1", data={**plan, "return_time": "07:00"}).get_data(as_text=True)
    assert "Return time must be after" in html and 'name="back" value="/admin/employees/1#movement"' in html
    # without back=edit, the Movement Plans page works as before
    assert client.post("/movement/1", data={**plan, "back": ""}).headers["Location"].endswith("/movement/1")

    # Administrative / Case Managers can edit plans from the Edit page
    for emp_id, user in [(2, "ana"), (3, "cal")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    ana, _ = staff_login(app, "ana", STAFF_PW)
    html = ana.get("/admin/employees/1").get_data(as_text=True)
    assert "ABC Works" in html and "Add Movement Plan" in html and 'action="/movement/1"' in html
    cal, _ = staff_login(app, "cal", STAFF_PW)
    assert 'action="/movement/1"' in cal.get("/admin/employees/1").get_data(as_text=True)

    # staff records have no movement section
    assert 'id="movement"' not in client.get("/admin/employees/2").get_data(as_text=True)


def test_inline_editing_on_lists(client, app):
    """Edit buttons open the item's form under it, and saving returns to the same list."""
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                          "csrf": token})

    # Sites: edit and a mistake both stay on the Sites list
    html = client.get("/admin/locations").get_data(as_text=True)
    assert 'data-edit="site-1"' in html and 'id="site-1"' in html and 'action="/admin/locations/1"' in html
    r = client.post("/admin/locations/1", data={"name": "Main Campus", "code": "main", "active": "on",
                                                "back": "/admin/locations", "csrf": token})
    assert r.headers["Location"].endswith("/admin/locations")
    html = client.post("/admin/locations/1", data={"name": "", "code": "main", "active": "on",
                                                   "back": "/admin/locations", "csrf": token}).get_data(as_text=True)
    assert "<h1>Sites</h1>" in html and '<details id="site-1" class="inline-edit" open>' in html
    assert "<h1>Edit Site</h1>" in client.get("/admin/locations/1").get_data(as_text=True)   # still works on its own

    # Movement Plans list: add and edit in place, filters kept
    client.post("/movement/new", data=plan_form(back="/movement", csrf=token))
    html = client.get("/movement?employee=1").get_data(as_text=True)
    assert 'id="new-plan"' in html and 'data-edit="plan-1"' in html and 'action="/movement/1"' in html
    assert 'name="back" value="/movement?employee=1#row-plan-1"' in html
    r = client.post("/movement/1", data=plan_form(destination="XYZ Depot", back="/movement?employee=1#row-plan-1",
                                                  csrf=token))
    assert r.headers["Location"].endswith("/movement?employee=1#row-plan-1")

    # Medications: change and discontinue from the resident's list
    client.post("/medications/resident/1", data=med_form(csrf=token))
    html = client.get("/medications/resident/1").get_data(as_text=True)
    assert 'data-edit="med-1"' in html and 'action="/medications/1"' in html and 'action="/medications/1/discontinue"' in html
    r = client.post("/medications/1", data=med_form(dose="2 tablets", change_reason="Per Dr. Lee",
                                                    back="/medications/resident/1", csrf=token))
    assert r.headers["Location"].endswith("/medications/resident/1")
    r = client.post("/medications/1/discontinue", data={"reason": "Course done", "back": "/medications/resident/1",
                                                        "csrf": token})
    assert r.headers["Location"].endswith("/medications/resident/1")
    with app.app_context():
        assert get_db().execute("SELECT dose, status FROM medications WHERE id=1").fetchone()[:] == (
            "2 tablets", "DISCONTINUED")

    # Verifications: change details from the resident's list
    client.post("/verifications/resident/1", data={
        "kind": "employment", "name": "Acme Roofing", "address": "12 Main St", "phone": "555-0100",
        "contact": "Dee Ross", "contact_role": "Foreman", "position": "Laborer", "csrf": token})
    html = client.get("/verifications/resident/1").get_data(as_text=True)
    assert 'data-edit="vf-1"' in html and 'action="/verifications/1"' in html
    r = client.post("/verifications/1", data={
        "name": "Acme Roofing", "address": "12 Main St", "phone": "555-0100", "contact": "Joe Fox",
        "contact_role": "Foreman", "position": "Laborer", "change_reason": "New supervisor",
        "back": "/verifications/resident/1", "csrf": token})
    assert r.headers["Location"].endswith("/verifications/resident/1")
    with app.app_context():
        assert get_db().execute("SELECT contact FROM vf_records WHERE id=1").fetchone()[0] == "Joe Fox"


def test_employee_editor_inline_on_employees_list(client, app):
    token = login(client)
    for name, uid, cat in [("Ivy", "I1", "in_house_resident"), ("Ana", "A1", "administrative")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})

    html = client.get("/admin/residents?category=in_house_resident").get_data(as_text=True)
    assert 'data-edit="emp-1"' in html and 'id="row-emp-1"' in html
    assert 'data-load="/admin/employees/1?inline=1&amp;back=/admin/residents?category%3Din_house_resident"' in html

    # the editor alone, with every form posting to the right place and coming back to the list
    frag = client.get("/admin/employees/1?inline=1&back=/admin/employees").get_data(as_text=True)
    assert "<html" not in frag and 'class="employee-editor"' in frag
    assert 'id="e1-movement"' in frag and 'id="e1-photo"' in frag          # ids unique on the list page
    assert frag.count('name="back" value="/admin/employees#emp-1"') >= 5
    assert '<form method="post" class' not in frag                          # no form posts to the list itself
    # an outside "back" is ignored
    assert "evil" not in client.get("/admin/employees/1?inline=1&back=//evil.example").get_data(as_text=True)
    # the full page is unchanged
    assert "<h1>Edit Employee</h1>" in client.get("/admin/employees/1").get_data(as_text=True)

    # Save goes back to the person's row; other actions reopen their editor
    form = {"name": "Ivy Reed", "tag_uid": "I1", "category": "in_house_resident", "active": "on",
            "back": "/admin/employees#emp-1", "csrf": token}
    r = client.post("/admin/employees/1", data=form)
    assert r.headers["Location"].endswith("/admin/employees#row-emp-1")
    r = client.post("/admin/employees/2", data={"action": "set_login", "username": "ana", "password": STAFF_PW,
                                               "back": "/admin/employees#emp-2", "csrf": token})
    assert r.headers["Location"].endswith("/admin/employees#emp-2")
    r = client.post("/medications/resident/1", data=med_form(back="/admin/employees#emp-1", csrf=token))
    assert r.headers["Location"].endswith("/admin/employees#emp-1")
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT name FROM employees WHERE id=1").fetchone()[0] == "Ivy Reed"
        assert db.execute("SELECT username FROM employees WHERE id=2").fetchone()[0] == "ana"

    # Administrative staff get the editor for residents only
    ana, _ = staff_login(app, "ana", STAFF_PW)
    assert 'data-edit="emp-1"' in ana.get("/admin/residents").get_data(as_text=True)
    html = ana.get("/admin/employees").get_data(as_text=True)
    assert "<td>Ana</td>" in html and 'data-edit="emp-2"' not in html
    assert ana.get("/admin/employees/2?inline=1&back=/admin/employees").status_code == 403



def test_separate_residents_list(client, app):
    token = login(client)
    for name, uid, cat in [("Ana", "A1", "administrative"), ("Sue", "S1", "security_monitor"),
                           ("Ivy", "I1", "in_house_resident"), ("Hal", "H1", "home_detention_resident")]:
        r = client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
        # adding someone lands on the list they belong on
        assert r.headers["Location"].endswith("/admin/residents" if "resident" in cat else "/admin/employees")

    staff = client.get("/admin/employees").get_data(as_text=True)
    assert "<td>Ana</td>" in staff and "<td>Sue</td>" in staff and "<td>Ivy</td>" not in staff and "<td>Hal</td>" not in staff
    assert "Add Employee" in staff and 'name="reg_no"' not in staff and "<th>Reg. #</th>" not in staff
    assert 'value="in_house_resident"' not in staff and "Residents Without A Register Number" not in staff

    res = client.get("/admin/residents").get_data(as_text=True)
    assert "<h1>Residents" in res and "Add Resident" in res
    assert "<td>Ivy</td>" in res and "<td>Hal</td>" in res and "<td>Ana</td>" not in res
    assert 'value="administrative"' not in res and 'name="reg_no"' in res and "<th>Reg. #</th>" in res
    assert "Residents Without A Register Number (2)" in res
    assert 'href="/admin/residents?category=home_detention_resident"' in res

    # a category from the other list is ignored as a filter
    assert "<td>Ivy</td>" in client.get("/admin/residents?category=administrative").get_data(as_text=True)
    # both lists are in the menu; saving a person returns to their own list
    assert 'href="/admin/residents"' in client.get("/admin").get_data(as_text=True)
    r = client.post("/admin/employees/3", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                               "active": "on", "csrf": token})
    assert r.headers["Location"].endswith("/admin/residents")
    # an unknown badge can be added as staff or as a resident
    client.post("/api/scan", json={"uid": "ZZ9"})
    dash = client.get("/admin").get_data(as_text=True)
    assert 'href="/admin/employees?uid=ZZ9"' in dash and 'href="/admin/residents?uid=ZZ9"' in dash


def test_case_managers_merged_into_administrative(app):
    with app.app_context():
        db = get_db()
        db.execute("INSERT INTO employees (name, tag_uid, category, created_at) VALUES ('Old', 'OLD1', 'case_manager', '2026-01-01T00:00:00')")
        db.commit()
    init_db(app)
    with app.app_context():
        assert get_db().execute("SELECT category FROM employees WHERE name = 'Old'").fetchone()[0] == "administrative"
    assert "case_manager" not in CATEGORY_LABELS and CATEGORY_LABELS["administrative"] == "Administrative / Case Managers"


def test_case_managers_see_and_add_residents(client, app):
    token = login(client)
    for name, uid, cat in [("Cal", "C1", "administrative"), ("Sue", "S1", "security_monitor"),
                           ("Ivy", "I1", "in_house_resident")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    for emp_id, user in [(1, "cal"), (2, "sue")]:
        client.post(f"/admin/employees/{emp_id}", data={"action": "set_login", "username": user,
                                                       "password": STAFF_PW, "csrf": token})
    cal, _ = staff_login(app, "cal", STAFF_PW)
    assert 'href="/admin/residents"' in cal.get("/staff").get_data(as_text=True)
    html = cal.get("/admin/residents").get_data(as_text=True)
    assert "<td>Ivy</td>" in html and 'data-edit="emp-3"' in html          # see and edit residents
    assert "Add Resident" in html                                      # one category with Administrative now
    assert cal.post("/admin/employees", data={"name": "X", "tag_uid": "X1", "category": "in_house_resident",
                                              "csrf": csrf_from(cal, "/staff")}).status_code == 302
    assert cal.get("/admin/employees").status_code == 200
    # Security Monitors don't get it
    sue, _ = staff_login(app, "sue", STAFF_PW)
    assert sue.get("/admin/residents").status_code == 403
    assert 'href="/admin/residents"' not in sue.get("/staff").get_data(as_text=True)


def test_staff_badge_numbers_only_shown_to_admin(client, app):
    token = login(client)
    for name, uid, cat in [("Ana", "ANATAG1", "administrative"), ("Cal", "CALTAG2", "administrative"),
                           ("Ivy", "IVYTAG3", "in_house_resident")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    client.post("/admin/employees/1", data={"action": "set_login", "username": "ana", "password": STAFF_PW,
                                            "csrf": token})
    ana, _ = staff_login(app, "ana", STAFF_PW)
    html = ana.get("/admin/employees").get_data(as_text=True)
    assert "<td>Cal</td>" in html and "CALTAG2" not in html and "<th>Tag ID</th>" not in html
    assert "IVYTAG3" in ana.get("/admin/residents").get_data(as_text=True)      # residents' are still shown
    assert "CALTAG2" in client.get("/admin/employees").get_data(as_text=True)   # and everyone's, to the admin


def test_redirects_stay_on_this_site(client):
    token = login(client)
    client.post("/admin/employees", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident", "csrf": token})
    for bad in ("/\t/evil.example", "/\\evil.example", "//evil.example", "https://evil.example"):
        r = client.post("/admin/employees/1", data={"name": "Ivy", "tag_uid": "I1", "category": "in_house_resident",
                                                    "active": "on", "back": bad, "csrf": token})
        assert r.status_code == 302 and "evil" not in r.headers["Location"], bad
        r = client.post("/login", query_string={"next": bad}, data={"username": "boss", "password": ADMIN_PW,
                                                                    "accept": "1", "csrf": token})
        assert r.status_code == 302 and "evil" not in r.headers["Location"], bad


def test_menu_tasks_and_help_only_offer_pages_that_open(app):
    """Every link in the menu, the start-page buttons and the How Do I page opens for that person."""
    admin = app.test_client()
    login(admin)
    t = csrf_from(admin, "/admin/employees")
    people = (("ada", "administrative"), ("cal", "administrative"), ("sue", "security_monitor"))
    for i, (name, cat) in enumerate(people, 1):
        admin.post("/admin/employees", data={"name": name.title(), "tag_uid": f"T{i}", "category": cat, "csrf": t})
        admin.post(f"/admin/employees/{i}", data={"action": "set_login", "username": name, "password": STAFF_PW, "csrf": t})
    clients = {"admin": admin, **{name: staff_login(app, name, STAFF_PW)[0] for name, _ in people}}
    pages = {}
    for who, c in clients.items():
        html = "".join(c.get(p).get_data(as_text=True) for p in ("/admin" if who == "admin" else "/staff", "/help"))
        assert "What Do You Need To Do?" in html and "How Do I…?" in html
        nav = re.search(r'<nav id="main-nav".*?</nav>', html, re.S).group(0)
        parts = [nav] + re.findall(r'<div class="task-grid">.*?</div>|<section class="card help">.*?</section>', html, re.S)
        links = {u.replace("&amp;", "&").split("#")[0] for part in parts for u in re.findall(r'href="([^"]+)"', part)}
        for url in sorted(links):
            assert c.get(url).status_code == 200, (who, url)
        pages[who] = links
    assert {"/admin/audit", "/admin/locations", "/eta", "/reports"} <= pages["admin"]
    assert {"/admin/employees", "/admin/residents", "/eta", "/reports"} <= pages["ada"] and pages["cal"] == pages["ada"]
    assert "/eta" in pages["sue"] and not {"/admin/residents", "/reports", "/admin/audit"} & pages["sue"]
    # the menu marks the page you're on, by its closest match
    nav = clients["sue"].get("/logbook/incidents/new").get_data(as_text=True)
    assert re.search(r'href="/logbook/incidents" class="on"', nav) and not re.search(r'href="/logbook" class="on"', nav)
    # the help page needs a sign-in, and the kiosk offers one clear way to do that
    anon = app.test_client()
    assert anon.get("/help").status_code == 302
    assert "Staff Sign In" in anon.get("/").get_data(as_text=True)


def test_privacy_policy_and_terms_are_public_and_linked(app):
    c = app.test_client()
    r = c.get("/privacy")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "<h1>Privacy Policy</h1>" in html and "administrator at your facility" in html
    assert "<h1>Terms And Conditions</h1>" in c.get("/terms").get_data(as_text=True)
    for page in ("/", "/login"):
        html = c.get(page).get_data(as_text=True)
        assert 'href="/privacy"' in html and 'href="/terms"' in html
    login(c)
    assert 'href="/privacy"' in c.get("/help").get_data(as_text=True)
    app.config["PRIVACY_CONTACT"] = "privacy@example.com"
    assert "privacy@example.com" in c.get("/privacy").get_data(as_text=True)
    # someone who must change their password first can still read it
    app.config["FORCE_PASSWORD_CHANGE"] = True
    with app.app_context():
        get_db().execute("UPDATE admins SET must_change_password = 1")
        get_db().commit()
    assert c.get("/help").status_code == 302 and c.get("/privacy").status_code == 200
    assert c.get("/terms").status_code == 200
