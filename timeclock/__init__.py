"""RFID time clock: scan a tag to go onsite, scan again to go offsite."""
import csv
import hmac
import io
import os
import secrets
import sqlite3
from datetime import timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import clock, eta, incidents, logbook, movement
from .db import (CATEGORIES, CATEGORY_LABELS, DEFAULT_CATEGORY, DIRECTION_LABELS, RESIDENT_CATEGORIES,
                 SECONDARY_TYPES, STAFF_CATEGORIES, TEST_RESULTS, TEST_TYPES, fmt, get_db, init_db, normalize_uid, now, parse)

MIN_PASSWORD_LENGTH = 8


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or _persistent_secret(app.instance_path),
        DATABASE=os.environ.get("TIMECLOCK_DB", os.path.join(app.instance_path, "timeclock.db")),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", "admin"),
        DEBOUNCE_SECONDS=int(os.environ.get("DEBOUNCE_SECONDS", "10")),
        SCAN_API_KEY=os.environ.get("SCAN_API_KEY", ""),
        COMPANY_NAME=os.environ.get("COMPANY_NAME", "S.Monitor Solutions"),
    )
    if test_config:
        app.config.update(test_config)

    init_db(app)

    @app.template_filter("dt")
    def _dt(ts, style="full"):
        if not ts:
            return ""
        d = parse(ts)
        if style == "time":
            return d.strftime("%H:%M:%S")
        if style == "date":
            return d.strftime("%a %b %d, %Y")
        if style == "hm":
            return d.strftime("%b %d %H:%M")
        return d.strftime("%a %b %d, %Y  %H:%M")

    app.jinja_env.filters["duration"] = clock.format_duration
    app.jinja_env.filters["ts"] = lambda ts: int(parse(ts).timestamp()) if ts else 0
    app.jinja_env.filters["direction"] = lambda d: DIRECTION_LABELS.get(d, d or "")
    app.jinja_env.filters["category"] = lambda key: CATEGORY_LABELS.get(key, key or "")

    @app.context_processor
    def _ctx():
        return {"company": app.config["COMPANY_NAME"], "csrf_token": _csrf_token,
                "is_admin": session.get("admin", False),
                "categories": CATEGORIES, "staff_categories": STAFF_CATEGORIES,
                "resident_categories": RESIDENT_CATEGORIES, "test_results": TEST_RESULTS,
                "secondary_types": SECONDARY_TYPES,
                "staff_user": _current_staff()}

    @app.before_request
    def _csrf_protect():
        if request.method == "POST" and request.endpoint != "api_scan":
            token = session.get("csrf")
            if not token or not hmac.compare_digest(token, request.form.get("csrf", "")):
                abort(400, "Invalid or missing form token. Reload the page and try again.")

    @app.get("/manifest.webmanifest")
    def manifest():
        """Lets phones add the app to the home screen and open it full screen."""
        icon = lambda name, size, kind: {"src": url_for("static", filename=name), "sizes": size, "type": kind}
        resp = jsonify({
            "name": app.config["COMPANY_NAME"], "short_name": "S.Monitor",
            "start_url": url_for("staff_log"), "scope": "/", "display": "standalone",
            "background_color": "#f4f6f8", "theme_color": "#1f6feb",
            "icons": [icon("icon-192.png", "192x192", "image/png"), icon("icon-512.png", "512x512", "image/png"),
                      icon("icon.svg", "any", "image/svg+xml")]})
        resp.mimetype = "application/manifest+json"
        return resp

    # ---------------------------------------------------------------- kiosk

    @app.get("/")
    def kiosk():
        return render_template("kiosk.html", scan_key=app.config["SCAN_API_KEY"],
                               overdue_alert=eta.can_see_alert(_current_staff()))

    @app.post("/api/scan")
    def api_scan():
        key = app.config["SCAN_API_KEY"]
        if key and not hmac.compare_digest(key, request.headers.get("X-Scan-Key", "")):
            return jsonify({"status": "error", "message": "Bad scan key"}), 401
        data = request.get_json(silent=True) or request.form
        result = clock.record_scan(data.get("uid"), app.config["DEBOUNCE_SECONDS"])
        # A Security Monitor or Case Manager scanning their own badge sees who is overdue.
        if result.get("category") in eta.ALERT_CATEGORIES and result["status"] in ("in", "out", "duplicate"):
            result["overdue"] = eta.overdue_list()
        return jsonify(result), (400 if result["status"] == "invalid" else 200)

    @app.get("/api/present")
    def api_present():
        return jsonify([{"name": r["name"], "since": r["since"], "category": r["category"],
                         "category_label": CATEGORY_LABELS.get(r["category"], r["category"])}
                        for r in clock.currently_in()])

    # ---------------------------------------------------------------- auth

    def admin_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not session.get("admin"):
                return redirect(url_for("login", next=request.path))
            return view(*a, **kw)
        return wrapped

    @app.route("/admin/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            if hmac.compare_digest(request.form.get("password", ""), app.config["ADMIN_PASSWORD"]):
                session["admin"] = True
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/admin") else url_for("dashboard"))
            flash("Wrong password.", "error")
        return render_template("admin/login.html",
                               default_pw=app.config["ADMIN_PASSWORD"] == "admin")

    @app.post("/admin/logout")
    def logout():
        session.pop("admin", None)
        return redirect(url_for("kiosk"))

    # ---------------------------------------------------------------- staff log

    def staff_required(view):
        """Staff Log access: a signed-in staff member, or the admin."""
        @wraps(view)
        def wrapped(*a, **kw):
            if not (_current_staff() or session.get("admin")):
                return redirect(url_for("staff_login", next=request.path))
            return view(*a, **kw)
        return wrapped

    @app.route("/staff/login", methods=["GET", "POST"])
    def staff_login():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            emp = get_db().execute("SELECT * FROM employees WHERE username = ? COLLATE NOCASE",
                                   (username,)).fetchone() if username else None
            if emp and emp["password_hash"] and check_password_hash(emp["password_hash"], password) \
                    and _staff_allowed(emp):
                session["staff_id"] = emp["id"]
                nxt = request.args.get("next", "")
                # Only follow local paths ("/eta"), never another site ("//evil.example").
                if nxt.startswith("/") and not nxt.startswith("//"):
                    return redirect(nxt)
                return redirect(url_for("staff_log"))
            flash("Wrong username or password, or this account doesn't have Staff Log access.", "error")
        return render_template("staff/login.html")

    @app.post("/staff/logout")
    def staff_logout():
        session.pop("staff_id", None)
        return redirect(url_for("staff_login"))

    def _results_filter():
        """BA/UA "Results" filter key from the query string, or "" for all scans."""
        results = request.args.get("results", "")
        return results if results in clock.RESULT_FILTERS else ""

    @app.get("/staff")
    @staff_required
    def staff_log():
        emp_id, start, end, cat = _filters()
        if not (emp_id or start or end or cat):
            end = now().strftime("%Y-%m-%d")
            start = (now() - timedelta(days=6)).strftime("%Y-%m-%d")
        results = _results_filter()
        return render_template(
            "staff/log.html",
            punches=clock.query_punches(emp_id, start, end, limit=2000, category=cat, results=results),
            employees=get_db().execute(
                "SELECT id, name, category FROM employees ORDER BY name COLLATE NOCASE").fetchall(),
            f={"employee": emp_id, "start": start or "", "end": end or "", "category": cat or "",
               "results": results},
            result_filters=clock.RESULT_FILTERS,
        )

    @app.post("/punches/<int:punch_id>/tests")
    @staff_required
    def set_tests(punch_id):
        """Record BA/UA results on a resident's scan. Each field is POS, NEG or empty (not tested)."""
        db = get_db()
        row = db.execute("""SELECT p.*, e.category FROM punches p JOIN employees e ON e.id = p.employee_id
                            WHERE p.id = ?""", (punch_id,)).fetchone()
        wants_json = request.headers.get("X-Requested-With") == "fetch"
        if row is None:
            abort(404)
        if row["category"] not in RESIDENT_CATEGORIES:
            msg = "BA/UA results can only be recorded for In House and Home Detention Residents."
            if wants_json:
                return jsonify({"ok": False, "message": msg}), 400
            flash(msg, "error")
            return redirect(request.referrer or url_for("staff_log"))
        values = {}
        for key in TEST_TYPES:
            v = request.form.get(key, "").upper()
            if v not in ("", *TEST_RESULTS):
                abort(400, "Invalid test result.")
            values[key] = v or None
        staff = _current_staff()
        by = f"{staff['name']}" if staff else "Admin"
        at = fmt(now())
        db.execute("UPDATE punches SET ba_result = ?, ua_result = ?, tests_by = ?, tests_at = ? WHERE id = ?",
                   (values["ba"], values["ua"], by, at, punch_id))
        db.commit()
        if wants_json:
            return jsonify({"ok": True, "ba": values["ba"], "ua": values["ua"], "by": by, "at": at})
        flash("Test results saved.", "ok")
        return redirect(request.referrer or url_for("staff_log"))

    # ---------------------------------------------------------------- secondary log

    def _who():
        staff = _current_staff()
        return staff["name"] if staff else "Admin"

    def _secondary_filters():
        emp_id, start, end, cat = _filters()
        kind = request.args.get("kind") or None
        return emp_id, start, end, (kind if kind in SECONDARY_TYPES else None)

    def _query_secondary(emp_id=None, start=None, end=None, kind=None, limit=None):
        sql = ["""SELECT s.*, e.name, e.category FROM secondary_log s
                  JOIN employees e ON e.id = s.employee_id WHERE 1=1"""]
        args = []
        for cond, val in (("s.employee_id = ?", emp_id), ("s.kind = ?", kind),
                          ("s.ts >= ?", start and start + "T00:00:00"),
                          ("s.ts <= ?", end and end + "T23:59:59")):
            if val:
                sql.append("AND " + cond)
                args.append(val)
        sql.append("ORDER BY s.ts DESC, s.id DESC")
        if limit:
            sql.append(f"LIMIT {int(limit)}")
        return get_db().execute(" ".join(sql), args).fetchall()

    def _residents():
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        return get_db().execute(
            f"SELECT id, name, category FROM employees WHERE category IN ({marks}) AND active = 1 "
            "ORDER BY name COLLATE NOCASE", RESIDENT_CATEGORIES).fetchall()

    @app.get("/secondary")
    @staff_required
    def secondary_log():
        emp_id, start, end, kind = _secondary_filters()
        if not (emp_id or start or end or kind):
            end = now().strftime("%Y-%m-%d")
            start = (now() - timedelta(days=6)).strftime("%Y-%m-%d")
        return render_template(
            "secondary.html",
            entries=_query_secondary(emp_id, start, end, kind, limit=2000),
            residents=_residents(),
            f={"employee": emp_id, "start": start or "", "end": end or "", "kind": kind or ""},
            today=now().strftime("%Y-%m-%d"), now_hm=now().strftime("%H:%M"),
        )

    @app.post("/secondary")
    @staff_required
    def add_secondary():
        emp_id = request.form.get("employee_id", type=int)
        kind = request.form.get("kind", "")
        result = request.form.get("result", "") or None
        note = request.form.get("note", "").strip()[:500]
        try:
            ts = fmt(parse(f"{request.form.get('date', '')}T{request.form.get('time', '').strip()}:00"))
        except ValueError:
            ts = None
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone() if emp_id else None
        if kind not in SECONDARY_TYPES or not ts:
            flash("Pick a type, a date and a 24-hour time (HH:MM).", "error")
        elif emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            flash("Pick an In House or Home Detention Resident.", "error")
        elif result and result not in SECONDARY_TYPES[kind]["results"]:
            flash("Invalid result.", "error")
        else:
            by, at = _who(), fmt(now())
            get_db().execute(
                """INSERT INTO secondary_log (employee_id, kind, ts, result, note, created_by, created_at,
                                              updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (emp_id, kind, ts, result, note, by, at, by if result else None, at if result else None))
            get_db().commit()
            flash(f"{SECONDARY_TYPES[kind]['label']} logged for {emp['name']}.", "ok")
        return redirect(request.referrer or url_for("secondary_log"))

    @app.post("/secondary/<int:entry_id>/result")
    @staff_required
    def set_secondary_result(entry_id):
        db = get_db()
        row = db.execute("SELECT * FROM secondary_log WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        result = request.form.get("result", "") or None
        if result and result not in SECONDARY_TYPES.get(row["kind"], {}).get("results", {}):
            abort(400, "Invalid result.")
        by, at = _who(), fmt(now())
        db.execute("UPDATE secondary_log SET result = ?, updated_by = ?, updated_at = ? WHERE id = ?",
                   (result, by, at, entry_id))
        db.commit()
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "result": result, "by": by, "at": at})
        flash("Saved.", "ok")
        return redirect(request.referrer or url_for("secondary_log"))

    @app.post("/secondary/<int:entry_id>/delete")
    @admin_required
    def delete_secondary(entry_id):
        get_db().execute("DELETE FROM secondary_log WHERE id = ?", (entry_id,))
        get_db().commit()
        flash("Entry deleted.", "ok")
        return redirect(request.referrer or url_for("secondary_log"))

    @app.get("/admin/secondary.csv")
    @admin_required
    def export_secondary():
        emp_id, start, end, kind = _secondary_filters()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "resident", "category", "type", "timestamp", "result", "note",
                    "logged_by", "logged_at", "result_set_by", "result_set_at"])
        for r in reversed(_query_secondary(emp_id, start, end, kind)):
            t = SECONDARY_TYPES.get(r["kind"], {"label": r["kind"], "results": {}})
            w.writerow([r["id"], r["name"], CATEGORY_LABELS.get(r["category"], r["category"]), t["label"],
                        r["ts"], t["results"].get(r["result"], ""), r["note"], r["created_by"], r["created_at"],
                        r["updated_by"] or "", r["updated_at"] or ""])
        name = f"secondary-log-{start or 'all'}-to-{end or 'all'}.csv"
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    # ---------------------------------------------------------------- admin

    @app.get("/admin")
    @admin_required
    def dashboard():
        today = now().strftime("%Y-%m-%d")
        db = get_db()
        present = clock.currently_in()
        return render_template(
            "admin/dashboard.html",
            present=present,
            present_by_cat={k: sum(1 for p in present if p["category"] == k) for k, _ in CATEGORIES},
            today_punches=clock.query_punches(start=today, end=today),
            unknown=db.execute("SELECT * FROM unknown_scans ORDER BY last_seen DESC").fetchall(),
            employee_count=db.execute("SELECT COUNT(*) FROM employees WHERE active = 1").fetchone()[0],
            overdue=eta.overdue_count(),
        )

    @app.get("/admin/employees")
    @admin_required
    def employees():
        rows = get_db().execute(
            """SELECT e.*, (SELECT direction FROM punches WHERE employee_id = e.id
                            ORDER BY ts DESC, id DESC LIMIT 1) AS last_dir,
                           (SELECT ts FROM punches WHERE employee_id = e.id
                            ORDER BY ts DESC, id DESC LIMIT 1) AS last_ts
               FROM employees e ORDER BY e.active DESC, e.name COLLATE NOCASE"""
        ).fetchall()
        cat = request.args.get("category") or ""
        counts = {k: sum(1 for r in rows if r["category"] == k) for k, _ in CATEGORIES}
        if cat:
            rows = [r for r in rows if r["category"] == cat]
        return render_template("admin/employees.html", employees=rows, counts=counts,
                               cat_filter=cat, prefill_uid=normalize_uid(request.args.get("uid")))

    @app.post("/admin/employees")
    @admin_required
    def add_employee():
        name = request.form.get("name", "").strip()
        uid = normalize_uid(request.form.get("tag_uid"))
        category = request.form.get("category", DEFAULT_CATEGORY)
        if not name or not uid:
            flash("Name and tag are both required.", "error")
            return redirect(url_for("employees", uid=uid))
        if category not in CATEGORY_LABELS:
            flash("Pick a valid category.", "error")
            return redirect(url_for("employees", uid=uid))
        db = get_db()
        try:
            db.execute("INSERT INTO employees (name, tag_uid, category, created_at) VALUES (?, ?, ?, ?)",
                       (name, uid, category, fmt(now())))
            db.execute("DELETE FROM unknown_scans WHERE tag_uid = ?", (uid,))
            db.commit()
            flash(f"Added {name} ({CATEGORY_LABELS[category]}) with tag {uid}.", "ok")
        except sqlite3.IntegrityError:
            flash(f"Tag {uid} is already assigned to someone else.", "error")
        return redirect(url_for("employees"))

    @app.route("/admin/employees/<int:emp_id>", methods=["GET", "POST"])
    @admin_required
    def edit_employee(emp_id):
        db = get_db()
        emp = db.execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None:
            abort(404)
        if request.method == "POST":
            action = request.form.get("action", "save")
            if action == "delete":
                db.execute("DELETE FROM employees WHERE id = ?", (emp_id,))
                db.commit()
                flash(f"Deleted {emp['name']} and their punches.", "ok")
                return redirect(url_for("employees"))
            if action == "set_login":
                return _set_staff_login(emp)
            if action == "remove_login":
                db.execute("UPDATE employees SET username = NULL, password_hash = NULL WHERE id = ?",
                           (emp_id,))
                db.commit()
                flash(f"Removed Staff Log login for {emp['name']}.", "ok")
                return redirect(url_for("edit_employee", emp_id=emp_id))
            name = request.form.get("name", "").strip()
            uid = normalize_uid(request.form.get("tag_uid"))
            active = 1 if request.form.get("active") else 0
            category = request.form.get("category", "")
            if not name or not uid:
                flash("Name and tag are both required.", "error")
            elif category not in CATEGORY_LABELS:
                flash("Pick a valid category.", "error")
            else:
                try:
                    db.execute("UPDATE employees SET name = ?, tag_uid = ?, category = ?, active = ? "
                               "WHERE id = ?", (name, uid, category, active, emp_id))
                    db.execute("DELETE FROM unknown_scans WHERE tag_uid = ?", (uid,))
                    db.commit()
                    flash("Saved.", "ok")
                    return redirect(url_for("employees"))
                except sqlite3.IntegrityError:
                    flash(f"Tag {uid} is already assigned to someone else.", "error")
        return render_template("admin/employee_edit.html", emp=emp)

    @app.post("/admin/unknown/<uid>/dismiss")
    @admin_required
    def dismiss_unknown(uid):
        get_db().execute("DELETE FROM unknown_scans WHERE tag_uid = ?", (uid,))
        get_db().commit()
        return redirect(url_for("dashboard"))

    def _filters():
        cat = request.args.get("category") or None
        return (request.args.get("employee", type=int),
                request.args.get("start") or None,
                request.args.get("end") or None,
                cat if cat in CATEGORY_LABELS else None)

    @app.get("/admin/logs")
    @admin_required
    def logs():
        emp_id, start, end, cat = _filters()
        results = _results_filter()
        if not (emp_id or start or end or cat):
            start = end = now().strftime("%Y-%m-%d")
        return render_template(
            "admin/logs.html",
            punches=clock.query_punches(emp_id, start, end, limit=2000, category=cat, results=results),
            report=clock.hours_report(emp_id, start, end, category=cat),
            employees=get_db().execute(
                "SELECT id, name, category FROM employees ORDER BY name COLLATE NOCASE").fetchall(),
            f={"employee": emp_id, "start": start or "", "end": end or "", "category": cat or "",
               "results": results},
            result_filters=clock.RESULT_FILTERS,
            today=now().strftime("%Y-%m-%d"),
            now_hm=now().strftime("%H:%M"),
        )

    @app.post("/admin/punches")
    @admin_required
    def add_punch():
        emp_id = request.form.get("employee_id", type=int)
        direction = request.form.get("direction")
        # The form sends a date plus a 24-hour HH:MM time; "ts" (YYYY-MM-DDTHH:MM) also works.
        when = request.form.get("ts") or (
            f"{request.form.get('date', '')}T{request.form.get('time', '').strip()}")
        try:
            ts = fmt(parse(when + ":00" if len(when) == 16 else when))
        except ValueError:
            ts = None
        if not emp_id or direction not in ("IN", "OUT") or not ts:
            flash("Pick an employee, Onsite/Offsite and a time.", "error")
        else:
            get_db().execute(
                "INSERT INTO punches (employee_id, direction, ts, source) VALUES (?, ?, ?, 'manual')",
                (emp_id, direction, ts))
            get_db().commit()
            flash("Manual punch added.", "ok")
        return redirect(request.referrer or url_for("logs"))

    @app.post("/admin/punches/<int:punch_id>/delete")
    @admin_required
    def delete_punch(punch_id):
        get_db().execute("DELETE FROM punches WHERE id = ?", (punch_id,))
        get_db().commit()
        flash("Punch deleted.", "ok")
        return redirect(request.referrer or url_for("logs"))

    @app.get("/admin/export.csv")
    @admin_required
    def export_csv():
        emp_id, start, end, cat = _filters()
        kind = request.args.get("kind", "punches")
        buf = io.StringIO()
        w = csv.writer(buf)
        if kind == "hours":
            w.writerow(["employee", "category", "onsite", "offsite", "hours", "note"])
            for r in clock.hours_report(emp_id, start, end, category=cat):
                label = CATEGORY_LABELS.get(r["category"], r["category"])
                for s in r["shifts"]:
                    note = "missing offsite" if s["missing_out"] else ("still onsite" if s.get("open") else "")
                    w.writerow([r["name"], label, s["in"], s["out"] or "", f"{s['seconds'] / 3600:.2f}", note])
                w.writerow([r["name"], label, "", "TOTAL", f"{r['total_seconds'] / 3600:.2f}", ""])
        else:
            w.writerow(["id", "employee", "category", "tag_uid", "status", "timestamp", "source",
                        "breathalyzer_ba", "urinalysis_ua", "tests_recorded_by", "tests_recorded_at"])
            for p in reversed(clock.query_punches(emp_id, start, end, category=cat,
                                                  results=_results_filter())):
                w.writerow([p["id"], p["name"], CATEGORY_LABELS.get(p["category"], p["category"]),
                            p["tag_uid"], DIRECTION_LABELS[p["direction"]], p["ts"], p["source"],
                            TEST_RESULTS.get(p["ba_result"], ""), TEST_RESULTS.get(p["ua_result"], ""),
                            p["tests_by"] or "", p["tests_at"] or ""])
        res = _results_filter() if kind != "hours" else ""
        name = (f"timeclock-{kind}-{cat + '-' if cat else ''}{res.replace('_', '-') + '-' if res else ''}"
                f"{start or 'all'}-to-{end or 'all'}.csv")
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    movement.register(app, staff_required, _current_staff)
    eta.register(app, _current_staff)
    logbook.register(app, staff_required, _current_staff)
    incidents.register(app, staff_required, _current_staff)

    return app


def _staff_allowed(emp):
    return bool(emp["active"]) and emp["category"] in STAFF_CATEGORIES


def _current_staff():
    """The signed-in staff member, or None. Rechecked on every request, so deactivating
    someone or moving them out of a staff category ends their access straight away."""
    if "staff_user" not in g:
        g.staff_user = None
        sid = session.get("staff_id")
        if sid:
            emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (sid,)).fetchone()
            if emp and emp["password_hash"] and _staff_allowed(emp):
                g.staff_user = emp
            else:
                session.pop("staff_id", None)
    return g.staff_user


def _set_staff_login(emp):
    back = redirect(url_for("edit_employee", emp_id=emp["id"]))
    if emp["category"] not in STAFF_CATEGORIES:
        flash("Only Administrative, Case Managers and Security Monitors can have a Staff Log login.", "error")
        return back
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or any(ch.isspace() for ch in username):
        flash("Enter a username with no spaces.", "error")
        return back
    if not password and not emp["password_hash"]:
        flash("Set a password.", "error")
        return back
    if password and len(password) < MIN_PASSWORD_LENGTH:
        flash(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", "error")
        return back
    db = get_db()
    try:
        if password:
            db.execute("UPDATE employees SET username = ?, password_hash = ? WHERE id = ?",
                       (username, generate_password_hash(password), emp["id"]))
        else:
            db.execute("UPDATE employees SET username = ? WHERE id = ?", (username, emp["id"]))
        db.commit()
    except sqlite3.IntegrityError:
        flash(f"The username {username!r} is already taken.", "error")
        return back
    flash(f"Staff Log login saved for {emp['name']} (username: {username}).", "ok")
    return back


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def _persistent_secret(instance_path):
    """Keep sessions valid across restarts without requiring SECRET_KEY to be set."""
    path = os.path.join(instance_path, "secret_key")
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    key = secrets.token_hex(32)
    with open(path, "w") as f:
        f.write(key)
    return key
