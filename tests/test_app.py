import re
from datetime import datetime, timedelta

import pytest

from timeclock import clock, create_app
from timeclock.db import get_db


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"),
                       "SECRET_KEY": "test", "ADMIN_PASSWORD": "pw", "DEBOUNCE_SECONDS": 10})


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
    assert r["category_label"] == "Administrative"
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
    assert client.get("/api/present").json[0]["name"] == "Ana"
    assert client.post("/api/scan", json={"uid": ""}).status_code == 400


def test_scan_key(app):
    app.config["SCAN_API_KEY"] = "s3cret"
    c = app.test_client()
    assert c.post("/api/scan", json={"uid": "X"}).status_code == 401
    assert c.post("/api/scan", json={"uid": "X"}, headers={"X-Scan-Key": "s3cret"}).status_code == 200


def login(client):
    html = client.get("/admin/login").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    assert client.post("/admin/login", data={"password": "pw", "csrf": token}).status_code == 302
    return token


def test_admin_requires_login(client):
    assert client.get("/admin").status_code == 302
    assert client.get("/admin/export.csv").status_code == 302


def test_admin_flow(client, app):
    token = login(client)
    client.post("/api/scan", json={"uid": "NEW1"})                    # unknown tag
    assert "Unregistered tags" in client.get("/admin").get_data(as_text=True)
    r = client.post("/admin/employees", data={"name": "Ben", "tag_uid": "new1", "csrf": token})
    assert r.status_code == 302
    assert "Unregistered tags" not in client.get("/admin").get_data(as_text=True)  # cleared
    assert client.post("/api/scan", json={"uid": "NEW1"}).json["status"] == "in"
    # duplicate tag rejected
    client.post("/admin/employees", data={"name": "Dup", "tag_uid": "NEW1", "csrf": token})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 1
    # manual punch + csv
    client.post("/admin/punches", data={"employee_id": 1, "direction": "OUT",
                                        "ts": "2099-01-01T17:00", "csrf": token})
    csv_text = client.get("/admin/export.csv?start=2099-01-01&end=2099-01-01").get_data(as_text=True)
    assert "Ben,Administrative,NEW1,Offsite,2099-01-01T17:00:00,manual" in csv_text
    assert client.get("/admin/logs").status_code == 200
    assert client.get("/admin/employees/1").status_code == 200


def test_csrf_required(client):
    login(client)
    assert client.post("/admin/employees", data={"name": "X", "tag_uid": "Y"}).status_code == 400


def test_categories(client, app):
    token = login(client)
    for name, uid, cat in [("Ana", "A1", "case_manager"), ("Sam", "S1", "security_monitor"),
                           ("Rex", "R1", "home_detention_resident")]:
        client.post("/admin/employees", data={"name": name, "tag_uid": uid, "category": cat, "csrf": token})
    # invalid category rejected
    client.post("/admin/employees", data={"name": "Bad", "tag_uid": "B1", "category": "nope", "csrf": token})
    with app.app_context():
        rows = {r["name"]: r["category"] for r in get_db().execute("SELECT name, category FROM employees")}
    assert rows == {"Ana": "case_manager", "Sam": "security_monitor", "Rex": "home_detention_resident"}

    for uid in ("A1", "S1", "R1"):
        client.post("/api/scan", json={"uid": uid})
    present = {p["name"]: p["category_label"] for p in client.get("/api/present").json}
    assert present["Rex"] == "Home Detention Residents"

    client.get("/admin")  # consume flash messages
    html = client.get("/admin/employees?category=security_monitor").get_data(as_text=True)
    assert "Sam" in html and "Ana" not in html
    csv_text = client.get("/admin/export.csv?category=case_manager").get_data(as_text=True)
    assert "Ana,Case Managers,A1,Onsite" in csv_text and "Sam" not in csv_text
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
    client.post("/admin/employees", data={"name": "Eve", "tag_uid": "E1", "category": "case_manager", "csrf": token})
    client.post("/admin/punches", data={"employee_id": 1, "direction": "IN", "date": "2099-02-03",
                                        "time": "17:45", "csrf": token})
    html = client.get("/admin/logs?start=2099-02-03&end=2099-02-03").get_data(as_text=True)
    assert "17:45" in html
    assert " PM" not in html and " AM" not in html
    with app.app_context():
        assert get_db().execute("SELECT ts FROM punches").fetchone()[0] == "2099-02-03T17:45:00"
