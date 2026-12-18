"""RFID time clock: scan a tag to go onsite, scan again to go offsite."""
import hmac
import io
import ipaddress
import os
import secrets
import sqlite3
import time
from datetime import timedelta
from functools import wraps

from flask import (Flask, Response, abort, current_app, flash, jsonify, make_response, redirect,
                   render_template, request, session, url_for)

from . import accountability, beds, call_log, clock, eta, homedetention, incidents, kiosks, people, photos, logbook, mar, medications, menu, movement, native, reports, security, sites, verifications, visitors
from .security import audit, audit_seen, actor_name, hash_password
from werkzeug.security import check_password_hash
from .sites import current_staff as _current_staff
from .db import (DETAIL_FIELDS, ReadableCSV, EYE_COLORS, HAIR_COLORS, SEXES, age_on, height_text)
from .db import (check_reg, live_version, CATEGORIES, CATEGORY_LABELS, DEFAULT_CATEGORY, DIRECTION_LABELS, RESIDENT_CATEGORIES,
                 NEEDS_SEARCHER, SECONDARY_TYPES, STAFF_CATEGORIES, TEST_RESULTS, TEST_TYPES, fmt, get_db, init_db, normalize_uid, now, parse)



def read_resident_details(form, today):
    """A resident's physical description from the edit form: (values, error)."""
    v = {"dob": form.get("dob", "").strip() or None, "sex": form.get("sex", "") or None,
         "eye_color": form.get("eye_color", "") or None, "hair_color": form.get("hair_color", "") or None,
         "marks": form.get("marks", "").strip()[:500] or None}
    if v["dob"]:
        try:
            age = age_on(v["dob"], today)
        except ValueError:
            return None, "Enter the date of birth as a date."
        if age < 14 or age > 110:
            return None, "Check the date of birth: that would make them " + str(age) + "."
    if v["sex"] and v["sex"] not in SEXES:
        return None, "Pick Male or Female, or leave sex blank."
    if v["eye_color"] and v["eye_color"] not in EYE_COLORS:
        return None, "Pick an eye color from the list."
    if v["hair_color"] and v["hair_color"] not in HAIR_COLORS:
        return None, "Pick a hair color from the list."
    feet, inches = form.get("height_ft", "").strip(), form.get("height_inch", "").strip()
    v["height_in"] = None
    if feet or inches:
        try:
            ft, inch = int(feet or 0), int(inches or 0)
        except ValueError:
            return None, "Enter height in whole feet and inches."
        if not (3 <= ft <= 7 and 0 <= inch <= 11):
            return None, "Enter height as feet (3 to 7) and inches (0 to 11)."
        v["height_in"] = ft * 12 + inch
    weight = form.get("weight_lb", "").strip()
    v["weight_lb"] = None
    if weight:
        try:
            v["weight_lb"] = int(round(float(weight)))
        except ValueError:
            return None, "Enter weight in pounds."
        if not 60 <= v["weight_lb"] <= 700:
            return None, "Enter weight in pounds (60 to 700)."
    return v, None


def create_app(test_config=None):
    # TIMECLOCK_INSTANCE keeps the database, keys and photos in a folder of your choosing (for example
    # outside a OneDrive or Dropbox folder, which would copy them to the cloud).
    app = Flask(__name__, instance_relative_config=True, instance_path=_instance_folder())
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or (test_config or {}).get("SECRET_KEY") or _persistent_secret(app.instance_path),
        DATABASE=os.environ.get("TIMECLOCK_DB", os.path.join(app.instance_path, "timeclock.db")),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", "admin"),
        # An optional second setup key; either one can create the first admin account.
        ADMIN_PASSWORD_2=os.environ.get("ADMIN_PASSWORD_2", ""),
        DEBOUNCE_SECONDS=int(os.environ.get("DEBOUNCE_SECONDS", "10")),
        SCAN_API_KEY=os.environ.get("SCAN_API_KEY", ""),
        COMPANY_NAME=os.environ.get("COMPANY_NAME", "S.Monitor Solutions"),
        # Security settings (see README, "Security and audit").
        SESSION_IDLE_MINUTES=int(os.environ.get("SESSION_IDLE_MINUTES", "15")),
        # Sign-ins with a badge (shared kiosk screens) end sooner when nobody's using them.
        BADGE_IDLE_MINUTES=int(os.environ.get("BADGE_IDLE_MINUTES", "5")),
        SESSION_MAX_HOURS=int(os.environ.get("SESSION_MAX_HOURS", "12")),
        LOCKOUT_ATTEMPTS=int(os.environ.get("LOCKOUT_ATTEMPTS", "5")),
        LOCKOUT_MINUTES=int(os.environ.get("LOCKOUT_MINUTES", "15")),
        PASSWORD_MIN_LENGTH=int(os.environ.get("PASSWORD_MIN_LENGTH", "12")),
        # Headcount times for sites that don't set their own, and how long a count stays due.
        COUNT_TIMES=os.environ.get("COUNT_TIMES", "00:00,04:00,08:00,12:00,16:00,20:00"),
        COUNT_WINDOW_MINUTES=int(os.environ.get("COUNT_WINDOW_MINUTES", "30")),
        # A scheduled medication dose can be given this many minutes either side of its time.
        MED_WINDOW_MINUTES=int(os.environ.get("MED_WINDOW_MINUTES", "60")),
        # How often an approved residence is re-inspected and a job re-verified, in days.
        # The iOS app (ios/, docs/testflight.md): the oldest app version this server supports, and
        # the app's ID (TEAMID.bundle.id) so links to this site open in the app.
        MIN_APP_VERSION=os.environ.get("MIN_APP_VERSION", "1.0"),
        IOS_APP_ID=os.environ.get("IOS_APP_ID", ""),
        HOME_INSPECT_DAYS=int(os.environ.get("HOME_INSPECT_DAYS", "30")),
        EMPLOYMENT_VERIFY_DAYS=int(os.environ.get("EMPLOYMENT_VERIFY_DAYS", "30")),
        # A resident's scan-in pops up on staff pages for this long, until BA/UA is recorded.
        CHECKIN_ALERT_MINUTES=int(os.environ.get("CHECKIN_ALERT_MINUTES", "30")),
        # In a browser tab that opened the kiosk, any other page goes back to the kiosk after this
        # many seconds with nobody touching it (kiosk-return.js). 0 turns it off.
        KIOSK_IDLE_SECONDS=int(os.environ.get("KIOSK_IDLE_SECONDS", "120")),
        # Home Detention Residents not reached within this many hours are flagged.
        HD_CONTACT_HOURS=int(os.environ.get("HD_CONTACT_HOURS", "4")),
        # Largest request accepted (resident photo uploads are the only big ones).
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
        FORCE_PASSWORD_CHANGE=os.environ.get("FORCE_PASSWORD_CHANGE", "1") != "0",
        LOGIN_BANNER=os.environ.get("LOGIN_BANNER", ""),
        # Who to ask about privacy or the terms, shown on /privacy and /terms (an email, phone number or address).
        PRIVACY_CONTACT=os.environ.get("PRIVACY_CONTACT", "").strip(),
        SESSION_COOKIE_SECURE=os.environ.get("SECURE_COOKIES", "0") == "1",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)
    if os.environ.get("TRUST_PROXY") == "1":
        # Behind a reverse proxy that terminates HTTPS: trust its X-Forwarded-* headers.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = _cloudflare_client(ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1))

    init_db(app)
    with app.app_context():
        people.migrate(get_db())
        kiosks.migrate(get_db())
        beds.migrate(get_db())
        visitors.migrate(get_db())
        get_db().commit()
    call_log.migrate(app)
    with app.app_context():
        from .db import _install_live_triggers
        _install_live_triggers(get_db())     # cover tables added above
        get_db().commit()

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
    app.jinja_env.filters["height"] = height_text
    app.jinja_env.globals.update(age_of=lambda dob: age_on(dob, now().date()), sexes=SEXES,
                                 eye_colors=EYE_COLORS, hair_colors=HAIR_COLORS)

    @app.context_processor
    def _ctx():
        return {"company": app.config["COMPANY_NAME"], "csrf_token": _csrf_token,
                "kiosk_idle": max(0, app.config["KIOSK_IDLE_SECONDS"]),
                "is_admin": session.get("admin", False),
                "categories": CATEGORIES, "staff_categories": STAFF_CATEGORIES,
                "resident_categories": RESIDENT_CATEGORIES, "test_results": TEST_RESULTS,
                "secondary_types": SECONDARY_TYPES, "entry_types": {**SECONDARY_TYPES, "official_call": call_log.ENTRY_TYPE},
                "staff_user": _current_staff(), "live_version": live_version}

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

    def _kiosk_site(code):
        """Site named in a kiosk link or scan (?site=<code>); None when not given."""
        if not code:
            return None
        site = sites.site_by_code(code)
        if site is None:
            abort(404, "No site with that kiosk code.")
        return site

    @app.get("/")
    def kiosk():
        # One site: this is its kiosk. Several: pick a site (each has its own kiosk link).
        active = sites.all_sites(active_only=True)
        if len(active) == 1:
            return _render_kiosk(active[0])
        if kiosks.device() is not None:          # an approved kiosk already knows its site
            return _render_kiosk(sites.get_site(kiosks.device()["location_id"]))
        return render_template("kiosk_sites.html", sites=active)

    @app.get("/kiosk/<code>")
    def site_kiosk(code):
        site = _kiosk_site(code)
        if not site["active"]:
            abort(404, "This site is not active.")
        return _render_kiosk(site)

    def _render_kiosk(site):
        staff = _current_staff()
        # Overdue banner: the admin, or a Security Monitor / Case Manager from this site.
        alert = eta.can_see_alert(staff) and (session.get("admin") or staff["location_id"] == site["id"])
        # Never send SCAN_API_KEY to the page: anyone on the internet can open it.
        resp = make_response(render_template("kiosk.html", site=site, overdue_alert=alert,
                                             can_scan=kiosks.may_scan(site), can_see=kiosks.may_see_names(site)))
        if kiosks.device() is not None:
            kiosks.set_cookie(resp, request.cookies[kiosks.COOKIE])      # renew it
        return resp

    @app.post("/api/scan")
    def api_scan():
        data = request.get_json(silent=True) or request.form
        site = _kiosk_site(data.get("site") or request.args.get("site"))
        if not kiosks.may_scan(site):
            return jsonify({"status": "error", "message": "This device isn't an approved kiosk. "
                            "Scan your badge at the kiosk."}), 401
        if site is None and kiosks.device() is not None:
            site = sites.get_site(kiosks.device()["location_id"])
        result = clock.record_scan(data.get("uid"), app.config["DEBOUNCE_SECONDS"],
                                   site_id=site["id"] if site else None)
        # A Security Monitor or Case Manager scanning their own badge sees who is overdue at the
        # site they scanned at.
        if result.get("category") in eta.ALERT_CATEGORIES and result["status"] in ("in", "out", "duplicate"):
            result["overdue"] = eta.overdue_list(site["id"] if site else result["location_id"])
        # A resident scanning in while staff (or the admin) are signed in at this kiosk: open their
        # check-in page (BA/UA and Secondary Log) on the kiosk. Never for an unattended kiosk.
        punch_id = result.pop("punch_id", None)
        if (result["status"] == "in" and result.get("category") in RESIDENT_CATEGORIES
                and (session.get("admin") or _current_staff()) and sites.in_scope(result["location_id"])):
            result["checkin_url"] = url_for("checkin", punch_id=punch_id, embed=1)
        result.pop("location_id", None)
        # A signed-in monitor badging in at this kiosk counts as activity for their session.
        if result.pop("employee_id", None) == session.get("staff_id") and result["status"] in ("in", "out", "duplicate"):
            session["last_seen"] = time.time()
        if site:
            result["site"] = site["name"]
        return jsonify(result), (400 if result["status"] == "invalid" else 200)

    @app.get("/api/changes")
    def api_changes():
        """Change counters for live updates: a page redraws when one it shows moves (see app.js).
        Only counts, nothing about the entries themselves, so the kiosk can use it signed out."""
        return jsonify(live_version())

    @app.get("/api/present")
    def api_present():
        site = _kiosk_site(request.args.get("site"))
        if site is None:                     # no site named: this kiosk's, or the signed-in person's
            sid = kiosks.device()["location_id"] if kiosks.device() is not None else sites.current_site_id()
            site = sites.get_site(sid)
        # Names only go to approved kiosks and people signed in; site is None for an admin viewing every site.
        if not (kiosks.may_see_names(site) if site else session.get("admin")):
            return jsonify({"error": "Sign in, or use an approved kiosk."}), 403
        return jsonify([{"name": r["name"], "since": r["since"], "category": r["category"],
                         "category_label": CATEGORY_LABELS.get(r["category"], r["category"])}
                        for r in clock.currently_in(site["id"] if site else None)])

    # ---------------------------------------------------------------- auth

    admin_required = security.register(app)

    # ---------------------------------------------------------------- staff log

    def staff_required(view):
        """Staff Log access: a signed-in staff member, or the admin."""
        @wraps(view)
        def wrapped(*a, **kw):
            if not (_current_staff() or session.get("admin")):
                return redirect(url_for("login", next=request.path))
            return view(*a, **kw)
        return wrapped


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
        kind = request.args.get("type", "")
        if kind != "scan" and kind not in SECONDARY_TYPES:
            kind = ""
        audit_seen("tests_viewed", "staff_log", "", {"employee_id": emp_id, "start": start, "end": end})
        # Scans and searches (vehicle searches, pat downs, bag checks) as one list, newest first.
        entries = []
        if kind in ("", "scan"):
            entries += [("scan", p) for p in clock.query_punches(
                emp_id, start, end, limit=2000, category=cat, results=results, site_id=sites.current_site_id())]
        if kind != "scan" and not results:             # a BA/UA results filter only concerns scans
            entries += [("search", s) for s in _query_secondary(emp_id, start, end, kind or None, limit=2000)
                        if not cat or s["category"] == cat]
        entries.sort(key=lambda e: (e[1]["ts"], e[1]["id"]), reverse=True)
        return render_template(
            "staff/log.html",
            entries=entries[:2000],
            employees=_people(), residents=_residents(),
            f={"employee": emp_id, "start": start or "", "end": end or "", "category": cat or "",
               "type": kind, "results": results},
            result_filters=clock.RESULT_FILTERS,
            today=now().strftime("%Y-%m-%d"), now_hm=now().strftime("%H:%M"),
        )

    def _people():
        """Everyone at the current site, for filter dropdowns."""
        where, args = sites.scope("location_id")
        return get_db().execute(f"SELECT id, name, category FROM employees WHERE 1=1{where} "
                                "ORDER BY name COLLATE NOCASE", args).fetchall()

    @app.post("/punches/<int:punch_id>/tests")
    @staff_required
    def set_tests(punch_id):
        """Record BA/UA results on a resident's scan. Each field is POS, NEG or empty (not tested)."""
        db = get_db()
        row = db.execute("""SELECT p.*, e.category, e.location_id AS home_site FROM punches p
                            JOIN employees e ON e.id = p.employee_id WHERE p.id = ?""", (punch_id,)).fetchone()
        wants_json = request.headers.get("X-Requested-With") == "fetch"
        if row is None:
            abort(404)
        sites.require(row["home_site"])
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
        if row["voided_at"]:
            abort(400, "That scan was voided.")
        by, at = actor_name(), fmt(now())
        ua_changed = values["ua"] != row["ua_result"]
        db.execute("UPDATE punches SET ba_result = ?, ua_result = ?, tests_by = ?, tests_at = ? WHERE id = ?",
                   (values["ba"], values["ua"], by, at, punch_id))
        if ua_changed:
            # A new or changed UA result needs a (new) second staff verification.
            kind, aid, _ = security.actor()
            db.execute("""UPDATE punches SET ua_by_key = ?, ua_verified_by = NULL, ua_verified_key = NULL,
                          ua_verified_at = NULL, ua_verified_how = NULL WHERE id = ?""",
                       (f"{kind}:{aid}" if values["ua"] else None, punch_id))
        db.commit()
        audit("tests_recorded", "punches", punch_id, {"ba": values["ba"], "ua": values["ua"],
                                                      "before": {"ba": row["ba_result"], "ua": row["ua_result"]}},
              site_id=row["home_site"])
        if wants_json:
            return jsonify({"ok": True, "ba": values["ba"], "ua": values["ua"], "by": by, "at": at,
                            "ua_changed": ua_changed})
        flash("Test results saved.", "ok")
        return redirect(request.referrer or url_for("staff_log"))

    @app.post("/punches/<int:punch_id>/ua-verify")
    @staff_required
    def verify_ua(punch_id):
        """A second staff member confirms a UA. It must be someone other than whoever recorded the result.
        Either the person signed in verifies it themselves, or they pick another staff member, who confirms
        with their badge (approved kiosks only) or their password."""
        db = get_db()
        row = db.execute("""SELECT p.*, e.name, e.location_id AS home_site FROM punches p
                            JOIN employees e ON e.id = p.employee_id WHERE p.id = ?""", (punch_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["home_site"])
        back = redirect(request.referrer or url_for("checkin", punch_id=punch_id))
        if row["voided_at"] or not row["ua_result"]:
            flash("There's no UA result on this scan to verify.", "error")
            return back
        if row["ua_verified_at"]:
            flash(f"This UA was already verified by {row['ua_verified_by']}.", "error")
            return back
        verifier_id = request.form.get("verifier_id", type=int)
        if verifier_id is None:                      # "Me": the person signed in
            kind, aid, name = security.actor()
            key, how = f"{kind}:{aid}", "signed in"
        else:
            emp = db.execute("SELECT * FROM employees WHERE id = ?", (verifier_id,)).fetchone()
            if emp is None or emp["id"] not in {s["id"] for s in _search_staff()}:
                flash("Pick a staff member at this site.", "error")
                return back
            cred = request.form.get("credential", "")
            device = kiosks.device()
            if security._locked(emp):
                flash(f"{emp['name']}'s account is locked. Ask an admin to unlock it.", "error")
                return back
            if device is not None and cred and normalize_uid(cred) == emp["tag_uid"]:
                how = f"badge at {device['name']}"
            elif emp["password_hash"] and cred and check_password_hash(emp["password_hash"], cred):
                how = "password"
            else:
                if emp["password_hash"] and cred:
                    security._record_failure("employees", emp, app.config)
                flash(f"That badge or password doesn't match {emp['name']}."
                      + ("" if device else " Badges only work on an approved kiosk; use their password."), "error")
                return back
            key, name = f"staff:{emp['id']}", emp["name"]
        if key == row["ua_by_key"]:
            flash("The UA must be verified by a different staff member from the one who recorded it.", "error")
            return back
        at = fmt(now())
        db.execute("UPDATE punches SET ua_verified_by = ?, ua_verified_key = ?, ua_verified_at = ?, ua_verified_how = ? "
                   "WHERE id = ?", (name, key, at, how, punch_id))
        db.commit()
        audit("ua_verified", "punches", punch_id, {"resident": row["name"], "ua": row["ua_result"],
                                                   "recorded_by": row["tests_by"], "verified_by": name, "how": how},
              site_id=row["home_site"])
        flash(f"UA verified by {name}.", "ok")
        return back

    # ---------------------------------------------------------------- resident check-in

    @app.get("/checkin/<int:punch_id>")
    @staff_required
    def checkin(punch_id):
        """A resident's scan-in with its BA/UA boxes and a Secondary Log form for them.
        ?embed=1 is the version shown over the kiosk."""
        p = get_db().execute("""SELECT p.*, e.name, e.category, e.location_id AS home_site FROM punches p
                                JOIN employees e ON e.id = p.employee_id WHERE p.id = ?""", (punch_id,)).fetchone()
        if p is None or p["category"] not in RESIDENT_CATEGORIES:
            abort(404)
        sites.require(p["home_site"])
        day = p["ts"][:10]
        audit_seen("tests_viewed", "punches", punch_id, {"employee_id": p["employee_id"]}, site_id=p["home_site"])
        embed = request.args.get("embed") == "1"
        resp = make_response(render_template(
            "checkin.html", p=p, embed=embed,
            person=get_db().execute("SELECT * FROM employees WHERE id = ?", (p["employee_id"],)).fetchone(),
            entries=_query_secondary(p["employee_id"], day, day),
            today=now().strftime("%Y-%m-%d"), now_hm=now().strftime("%H:%M"),
            site=sites.get_site(p["location_id"]) if p["location_id"] else None))
        if embed:
            # The kiosk (same app) shows this page in a frame; every other page stays unframeable.
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; form-action 'self'; "
                "base-uri 'self'; object-src 'none'")
        return resp

    @app.get("/api/checkins")
    @staff_required
    def api_checkins():
        """Residents who scanned in recently at the current site and have no BA/UA result yet,
        for the pop-up notice on staff and admin pages."""
        since = fmt(now() - timedelta(minutes=app.config["CHECKIN_ALERT_MINUTES"]))
        where, args = sites.scope("e.location_id")
        cats = tuple(RESIDENT_CATEGORIES)
        rows = get_db().execute(
            f"""SELECT p.id, p.ts, e.name, e.category FROM punches p JOIN employees e ON e.id = p.employee_id
                WHERE p.direction = 'IN' AND p.voided_at IS NULL AND p.ts >= ?
                  AND p.ba_result IS NULL AND p.ua_result IS NULL
                  AND e.category IN ({",".join("?" * len(cats))}){where}
                ORDER BY p.ts DESC, p.id DESC LIMIT 20""", (since, *cats, *args)).fetchall()
        return jsonify([{"id": r["id"], "name": r["name"], "time": r["ts"],
                         "category": r["category"], "category_label": CATEGORY_LABELS.get(r["category"], r["category"]),
                         "url": url_for("checkin", punch_id=r["id"])} for r in rows])

    # ---------------------------------------------------------------- secondary log

    _who = actor_name

    def _secondary_filters():
        emp_id, start, end, cat = _filters()
        kind = request.args.get("kind") or None
        return emp_id, start, end, (kind if kind in SECONDARY_TYPES else None)

    def _query_secondary(emp_id=None, start=None, end=None, kind=None, limit=None):
        where, args = sites.scope("e.location_id")
        sql = ["""SELECT s.*, e.name, e.category, e.location_id FROM secondary_log s
                  JOIN employees e ON e.id = s.employee_id WHERE 1=1""" + where]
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

    def _search_staff():
        """Active staff at the current site, for "Searched By" and the UA verifier picker."""
        marks = ",".join("?" * len(STAFF_CATEGORIES))
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"SELECT id, name, category FROM employees WHERE category IN ({marks}) AND active = 1{where} "
            "ORDER BY name COLLATE NOCASE", (*STAFF_CATEGORIES, *args)).fetchall()

    @app.context_processor
    def _search_ctx():
        # A function, so the query only runs on pages that show the forms.
        return {"search_staff": _search_staff, "needs_searcher": NEEDS_SEARCHER}

    def _residents():
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"SELECT id, name, category FROM employees WHERE category IN ({marks}) AND active = 1{where} "
            "ORDER BY name COLLATE NOCASE", (*RESIDENT_CATEGORIES, *args)).fetchall()

    @app.get("/secondary")
    @staff_required
    def secondary_log():
        """The old address: searches are in the Staff Log now."""
        args = request.args.to_dict()
        if args.get("kind"):
            args["type"] = args.pop("kind")
        return redirect(url_for("staff_log", **args))

    @app.post("/secondary")
    @staff_required
    def add_secondary():
        emp_id = request.form.get("employee_id", type=int)
        # Several types can be ticked at once; each becomes its own entry with the same time and note.
        kinds = list(dict.fromkeys(request.form.getlist("kind")))
        # Each type's result comes from "result_<kind>"; a single type may also send plain "result".
        results = {k: (request.form.get(f"result_{k}", "")
                       or (request.form.get("result", "") if len(kinds) == 1 else "")) or None for k in kinds}
        note = request.form.get("note", "").strip()[:500]
        stored = request.form.get("contraband_stored", "").strip()[:200]
        staff_ids = {s["id"]: s["name"] for s in _search_staff()}
        searchers = [staff_ids[i] for i in dict.fromkeys(request.form.getlist("searched_by", type=int))
                     if i in staff_ids]
        try:
            ts = fmt(parse(f"{request.form.get('date', '')}T{request.form.get('time', '').strip()}:00"))
        except ValueError:
            ts = None
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone() if emp_id else None
        found = [k for k, r in results.items() if r and r == SECONDARY_TYPES.get(k, {}).get("flag")]
        if not kinds or any(k not in SECONDARY_TYPES for k in kinds) or not ts:
            flash("Tick at least one type, and enter a date and a 24-hour time (HH:MM).", "error")
        elif emp is None or emp["category"] not in RESIDENT_CATEGORIES or not sites.in_scope(emp["location_id"]):
            flash("Pick an In House or Home Detention Resident.", "error")
        elif any(r and r not in SECONDARY_TYPES[k]["results"] for k, r in results.items()):
            flash("Invalid result.", "error")
        elif any(k in NEEDS_SEARCHER for k in kinds) and not searchers:
            flash("Pick the staff who searched the vehicle (Searched By).", "error")
        elif found and not stored:
            flash("Contraband was found: enter where it was put (e.g. evidence locker 2, bag #1145).", "error")
        else:
            by, at = _who(), fmt(now())
            for kind in kinds:
                result = results[kind]
                is_found = kind in found
                cur = get_db().execute(
                    """INSERT INTO secondary_log (employee_id, kind, ts, result, note, created_by, created_at,
                                                  updated_by, updated_at, searched_by, contraband_stored,
                                                  contraband_by, contraband_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (emp_id, kind, ts, result, note, by, at, by if result else None, at if result else None,
                     ", ".join(searchers) if kind in NEEDS_SEARCHER else None,
                     stored if is_found else None, by if is_found else None, at if is_found else None))
                get_db().commit()
                audit("secondary_added", "secondary_log", cur.lastrowid,
                      {"employee_id": emp_id, "kind": kind, "ts": ts, "result": result,
                       "searched_by": ", ".join(searchers) if kind in NEEDS_SEARCHER else None,
                       "contraband_stored": stored if is_found else None}, site_id=emp["location_id"])
            labels = ", ".join(SECONDARY_TYPES[k]["label"] for k in kinds)
            flash(f"{labels} logged for {emp['name']}.", "ok")
        return redirect(request.referrer or url_for("staff_log"))

    @app.post("/secondary/<int:entry_id>/result")
    @staff_required
    def set_secondary_result(entry_id):
        db = get_db()
        row = db.execute("""SELECT s.*, e.location_id FROM secondary_log s JOIN employees e ON e.id = s.employee_id
                            WHERE s.id = ?""", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        if row["voided_at"]:
            abort(400, "That entry was voided.")
        result = request.form.get("result", "") or None
        if result and result not in SECONDARY_TYPES.get(row["kind"], {}).get("results", {}):
            abort(400, "Invalid result.")
        by, at = _who(), fmt(now())
        db.execute("UPDATE secondary_log SET result = ?, updated_by = ?, updated_at = ? WHERE id = ?",
                   (result, by, at, entry_id))
        db.commit()
        audit("secondary_result", "secondary_log", entry_id, {"result": result, "before": row["result"]},
              site_id=row["location_id"])
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "result": result, "by": by, "at": at})
        flash("Saved.", "ok")
        return redirect(request.referrer or url_for("staff_log"))

    @app.post("/secondary/<int:entry_id>/contraband")
    @staff_required
    def set_contraband_stored(entry_id):
        """Where found contraband was put, for an entry whose result is Contraband Found."""
        db = get_db()
        row = db.execute("""SELECT s.*, e.location_id FROM secondary_log s JOIN employees e ON e.id = s.employee_id
                            WHERE s.id = ?""", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        stored = request.form.get("contraband_stored", "").strip()[:200]
        t = SECONDARY_TYPES.get(row["kind"], {})
        if row["voided_at"] or row["result"] != t.get("flag"):
            flash("Only an entry with contraband found needs where it was put.", "error")
        elif not stored:
            flash("Enter where the contraband was put.", "error")
        elif stored != (row["contraband_stored"] or ""):
            by, at = _who(), fmt(now())
            db.execute("UPDATE secondary_log SET contraband_stored = ?, contraband_by = ?, contraband_at = ? "
                       "WHERE id = ?", (stored, by, at, entry_id))
            db.commit()
            audit("contraband_stored", "secondary_log", entry_id,
                  {"stored": stored, "before": row["contraband_stored"]}, site_id=row["location_id"])
            flash("Saved where the contraband was put.", "ok")
        return redirect(request.referrer or url_for("staff_log"))

    @app.post("/secondary/<int:entry_id>/void")
    @admin_required
    def void_secondary(entry_id):
        row = get_db().execute("SELECT * FROM secondary_log WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        site = sites.employee_site(row["employee_id"])
        sites.require(site)
        reason = request.form.get("reason", "").strip()[:300]
        if row["voided_at"]:
            flash("That entry is already voided.", "error")
        elif not reason:
            flash("Give a reason for voiding the entry.", "error")
        else:
            get_db().execute("UPDATE secondary_log SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), actor_name(), reason, entry_id))
            get_db().commit()
            audit("secondary_voided", "secondary_log", entry_id, {"reason": reason}, site_id=site)
            flash("Entry voided. It stays in the log, struck through.", "ok")
        return redirect(request.referrer or url_for("staff_log"))

    @app.get("/admin/secondary.csv")
    @admin_required
    def export_secondary():
        emp_id, start, end, kind = _secondary_filters()
        buf = io.StringIO()
        w = ReadableCSV(buf)
        w.writerow(["Record #", "Resident", "Category", "Site", "Type", "Date And Time", "Result", "Note",
                    "Logged By", "Logged At", "Result Set By", "Result Set At", "Searched By",
                    "Contraband Stored At", "Contraband Recorded By", "Contraband Recorded At", "Voided At",
                    "Voided By", "Void Reason"])
        site_names = sites.names()
        for r in reversed(_query_secondary(emp_id, start, end, kind)):
            t = SECONDARY_TYPES.get(r["kind"], {"label": r["kind"], "results": {}})
            w.writerow([r["id"], r["name"], CATEGORY_LABELS.get(r["category"], r["category"]),
                        site_names.get(r["location_id"], ""), t["label"],
                        r["ts"], t["results"].get(r["result"], ""), r["note"], r["created_by"], r["created_at"],
                        r["updated_by"] or "", r["updated_at"] or "", r["searched_by"] or "",
                        r["contraband_stored"] or "", r["contraband_by"] or "", r["contraband_at"] or "",
                        r["voided_at"] or "", r["voided_by"] or "", r["void_reason"] or ""])
        name = f"secondary-log-{start or 'all'}-to-{end or 'all'}.csv"
        audit("export", "secondary_log", "", {"file": name, "employee": emp_id, "kind": kind})
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    # ---------------------------------------------------------------- admin

    @app.get("/admin")
    @admin_required
    def dashboard():
        today = now().strftime("%Y-%m-%d")
        db = get_db()
        sid = sites.current_site_id()
        present = clock.currently_in(sid)
        where, args = sites.scope("location_id")
        # Unregistered tags: those seen at this site's kiosk (or anywhere, when viewing all sites).
        unknown_where = " WHERE location_id = ? OR location_id IS NULL" if sid else ""
        return render_template(
            "admin/dashboard.html",
            present=present,
            present_by_cat={k: sum(1 for p in present if p["category"] == k) for k, _ in CATEGORIES},
            today_punches=clock.query_punches(start=today, end=today, site_id=sid),
            unknown=db.execute(f"SELECT * FROM unknown_scans{unknown_where} ORDER BY last_seen DESC",
                               args).fetchall(),
            employee_count=db.execute(f"SELECT COUNT(*) FROM employees WHERE active = 1{where}",
                                      args).fetchone()[0],
            overdue=eta.overdue_count(sid),
            site_summary=None if sid else _site_summary(),
            missing_reg=_missing_reg_count(),
        )

    def _site_summary():
        """Per-site numbers for the all-sites dashboard."""
        rows = []
        present = clock.currently_in()
        for site in sites.all_sites():
            rows.append({"site": site,
                         "onsite": sum(1 for p in present if p["at_site"] == site["id"]),
                         "people": get_db().execute("SELECT COUNT(*) FROM employees WHERE active = 1 AND "
                                                    "location_id = ?", (site["id"],)).fetchone()[0],
                         "overdue": eta.overdue_count(site["id"])})
        return rows

    def _missing_reg(limit=None):
        """Active residents with no register number, in the current site scope."""
        where, args = sites.scope("location_id")
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        return get_db().execute(
            f"""SELECT id, name, category, location_id FROM employees WHERE active = 1 AND reg_no IS NULL
                AND category IN ({marks}){where} ORDER BY name COLLATE NOCASE""",
            (*RESIDENT_CATEGORIES, *args)).fetchall()

    def _missing_reg_count():
        return len(_missing_reg())

    @app.post("/admin/employees/reg-numbers")
    @admin_required
    def assign_reg_numbers():
        """Assign register numbers to several residents at once. Blank rows are skipped."""
        db = get_db()
        saved, errors = [], []
        for emp in _missing_reg():
            raw = request.form.get(f"reg_{emp['id']}", "")
            reg, err = check_reg(raw, emp["id"])
            if err:
                errors.append(f"{emp['name']}: {err}")
            elif reg:
                db.execute("UPDATE employees SET reg_no = ? WHERE id = ?", (reg, emp["id"]))
                db.commit()
                audit("employee_updated", "employees", emp["id"], {"reg_no": [None, reg]},
                      site_id=emp["location_id"])
                saved.append(f"{emp['name']} ({reg})")
        for e in errors:
            flash(e, "error")
        if saved:
            flash("Register numbers saved: " + ", ".join(saved) + ".", "ok")
        elif not errors:
            flash("Nothing to save. Enter a register number next to a resident.", "error")
        return redirect(url_for("residents_list") + "#reg-numbers")

    def employee_adder_required(view):
        """The admin, or Administrative staff (held to their own site by sites.scope)."""
        @wraps(view)
        def wrapped(*a, **kw):
            if not (_current_staff() or session.get("admin")):
                return redirect(url_for("login", next=request.path))
            if not sites.employee_adder():
                abort(403)
            return view(*a, **kw)
        return wrapped

    def resident_editor_required(view):
        """The admin, Administrative staff and Case Managers: everyone who can edit residents."""
        @wraps(view)
        def wrapped(*a, **kw):
            if not (_current_staff() or session.get("admin")):
                return redirect(url_for("login", next=request.path))
            if not sites.resident_editor():
                abort(403)
            return view(*a, **kw)
        return wrapped

    # Two lists of people: Employees (staff) and Residents, each with its own add form and filters.
    def list_for(category):
        """The list a person of this category is on."""
        return "residents_list" if category in RESIDENT_CATEGORIES else "employees"

    @app.get("/admin/employees")
    @employee_adder_required
    def employees():
        return _people_list("employees")

    @app.get("/admin/residents")
    @resident_editor_required
    def residents_list():
        """Case Managers see this list too (and edit from it), but only the admin and Administrative staff
        can add people."""
        return _people_list("residents")

    def _people_list(group):
        group_cats = [(k, label) for k, label in CATEGORIES if (k in RESIDENT_CATEGORIES) == (group == "residents")]
        marks = ",".join("?" * len(group_cats))
        where, args = sites.scope("e.location_id")
        where = f" AND e.category IN ({marks})" + where
        args = [k for k, _ in group_cats] + args
        rows = get_db().execute(
            f"""SELECT e.*, (SELECT direction FROM punches WHERE employee_id = e.id AND voided_at IS NULL
                            ORDER BY ts DESC, id DESC LIMIT 1) AS last_dir,
                           (SELECT ts FROM punches WHERE employee_id = e.id AND voided_at IS NULL
                            ORDER BY ts DESC, id DESC LIMIT 1) AS last_ts
               FROM employees e WHERE 1=1{where} ORDER BY e.active DESC, e.name COLLATE NOCASE""", args
        ).fetchall()
        show_archived = request.args.get("archived") == "1"
        archived_count = sum(1 for r in rows if r["archived_at"])
        rows = [r for r in rows if bool(r["archived_at"]) == show_archived]
        cat = request.args.get("category") or ""
        counts = {k: sum(1 for r in rows if r["category"] == k) for k, _ in group_cats}
        if cat in counts:
            rows = [r for r in rows if r["category"] == cat]
        else:
            cat = ""
        return render_template("admin/employees.html", employees=rows, counts=counts, group=group,
                               group_categories=group_cats, list_endpoint=request.endpoint,
                               cat_filter=cat, prefill_uid=normalize_uid(request.args.get("uid")),
                               show_archived=show_archived, archived_count=archived_count,
                               missing_reg=[] if group != "residents" or show_archived or not session.get("admin")
                               else _missing_reg())

    @app.post("/admin/employees")
    @employee_adder_required
    def add_employee():
        """Add a person. The admin picks any site; Administrative staff always add to their own site."""
        name = request.form.get("name", "").strip()
        uid = normalize_uid(request.form.get("tag_uid"))
        category = request.form.get("category", DEFAULT_CATEGORY)
        listing = list_for(category)
        if session.get("admin"):
            site_id = (request.form.get("location_id", type=int) or sites.current_site_id()
                       or sites.default_site_id())
        else:
            site_id = sites.current_site_id()
        if not name or not uid:
            flash("Name and tag are both required.", "error")
            return redirect(url_for(listing, uid=uid))
        if category not in CATEGORY_LABELS:
            flash("Pick a valid category.", "error")
            return redirect(url_for(listing, uid=uid))
        if sites.get_site(site_id) is None:
            flash("Pick a site.", "error")
            return redirect(url_for(listing, uid=uid))
        reg, err = check_reg(request.form.get("reg_no"))
        if reg and category not in RESIDENT_CATEGORIES:
            err = "Only residents have a register number."
        if err:
            flash(err, "error")
            return redirect(url_for(listing, uid=uid))
        db = get_db()
        try:
            cur = db.execute("INSERT INTO employees (name, tag_uid, category, created_at, location_id, reg_no) "
                             "VALUES (?, ?, ?, ?, ?, ?)", (name, uid, category, fmt(now()), site_id, reg))
            db.execute("DELETE FROM unknown_scans WHERE tag_uid = ?", (uid,))
            db.commit()
            audit("employee_created", "employees", cur.lastrowid,
                  {"name": name, "tag_uid": uid, "category": category, "reg_no": reg}, site_id=site_id)
            flash(f"Added {name} ({CATEGORY_LABELS[category]}) with tag {uid}." + (
                " Add their register number when you have it." if category in RESIDENT_CATEGORIES and not reg else ""),
                "ok")
        except sqlite3.IntegrityError:
            flash(f"Tag {uid} is already assigned to someone else.", "error")
        return redirect(url_for(listing))

    @app.route("/admin/employees/<int:emp_id>", methods=["GET", "POST"])
    @staff_required
    def edit_employee(emp_id):
        """The admin edits anyone. Administrative staff and Case Managers edit residents at their own site
        (everything on the page; residents have no logins, and a resident stays a resident)."""
        db = get_db()
        emp = db.execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None:
            abort(404)
        admin = bool(session.get("admin"))
        if not admin:
            if not sites.resident_editor() or emp["category"] not in RESIDENT_CATEGORIES:
                abort(403)
            sites.require(emp["location_id"])
        done = url_for(list_for(emp["category"])) if admin else url_for("edit_employee", emp_id=emp_id)
        # Opened in the person's row on the Employees list: saving goes back to the list (the row), and the
        # other actions reopen the editor there. Otherwise this page, as before.
        back = security.safe_back("")
        listing = back.split("#")[0]
        stay = back or url_for("edit_employee", emp_id=emp_id)
        if listing:
            done = f"{listing}#row-emp-{emp_id}"
        if request.method == "POST":
            action = request.form.get("action", "save")
            if not admin and action in ("set_login", "unlock", "remove_login"):
                abort(403)
            if action == "delete":
                # Records about a person are never destroyed: only someone added by mistake, with no
                # records at all, can be deleted. Everyone else is deactivated instead.
                records = db.execute(
                    """SELECT (SELECT COUNT(*) FROM punches WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM secondary_log WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM call_log WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM movement_plans WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM logbook WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM incident_people WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM count_entries WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM unaccounted WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM medication_history WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM vf_records WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM religious_requests WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM itineraries WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM hd_plans WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM travel_log WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM bed_assignments WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM isolation_flags WHERE employee_id = :e)
                            + (SELECT COUNT(*) FROM visitor_log WHERE employee_id = :e)""",
                    {"e": emp_id}).fetchone()[0]
                if records:
                    flash(f"{emp['name']} has {records} record{'s' if records != 1 else ''} on file, so they can't "
                          "be deleted. Untick Active to deactivate them instead.", "error")
                    return redirect(stay)
                db.execute("DELETE FROM employees WHERE id = ?", (emp_id,))
                db.commit()
                audit("employee_deleted", "employees", emp_id, {"name": emp["name"], "tag": emp["tag_uid"]},
                      site_id=emp["location_id"])
                flash(f"Deleted {emp['name']}.", "ok")
                return redirect(listing or (url_for(list_for(emp["category"])) if admin else url_for("medications")))
            if action in ("archive", "restore", "transfer"):
                if action == "archive":
                    ok, msg = people.archive(emp, request.form.get("archive_reason"))
                elif action == "restore":
                    ok, msg = people.restore(emp)
                else:
                    ok, msg = people.transfer(emp, sites.get_site(request.form.get("to_site", type=int)),
                                              request.form.get("transfer_reason"))
                flash(msg, "ok" if ok else "error")
                return redirect(stay)
            if emp["archived_at"]:
                flash(f"{emp['name']} is archived. Restore them before making changes.", "error")
                return redirect(stay)
            if action == "set_login":
                return _set_staff_login(emp)
            if action == "unlock":
                db.execute("UPDATE employees SET failed_attempts = 0, locked_until = NULL WHERE id = ?", (emp_id,))
                db.commit()
                audit("account_unlocked", "employees", emp_id, site_id=emp["location_id"])
                flash(f"Unlocked {emp['name']}'s Staff Log login.", "ok")
                return redirect(stay)
            if action == "remove_login":
                db.execute("UPDATE employees SET username = NULL, password_hash = NULL WHERE id = ?",
                           (emp_id,))
                db.commit()
                security.end_sessions("employees", emp_id)
                audit("staff_login_removed", "employees", emp_id, site_id=emp["location_id"])
                flash(f"Removed Staff Log login for {emp['name']}.", "ok")
                return redirect(stay)
            name = request.form.get("name", "").strip()
            uid = normalize_uid(request.form.get("tag_uid"))
            active = 1 if request.form.get("active") else 0
            category = request.form.get("category", "")
            site_id = emp["location_id"]          # changed only by a transfer, so every move is on record
            reg, reg_err = check_reg(request.form.get("reg_no"), emp_id)
            details = {k: emp[k] for k in DETAIL_FIELDS}          # kept as they are for non-residents
            if category in RESIDENT_CATEGORIES and not reg_err:
                details, reg_err = read_resident_details(request.form, now().date())
            if reg and category not in RESIDENT_CATEGORIES:
                reg_err = "Only residents have a register number."
            if emp["reg_no"] and not reg and not reg_err and category in RESIDENT_CATEGORIES:
                reg_err = "A register number can be corrected but not removed."
            if reg_err:
                flash(reg_err, "error")
            elif not name or not uid:
                flash("Name and tag are both required.", "error")
            elif category not in CATEGORY_LABELS or (not admin and category not in RESIDENT_CATEGORIES):
                flash("Pick a valid category.", "error")
            elif sites.get_site(site_id) is None:
                flash("Pick a site.", "error")
            else:
                try:
                    db.execute("UPDATE employees SET name = ?, tag_uid = ?, category = ?, active = ?, "
                               "location_id = ?, reg_no = ?, "
                               + ", ".join(f"{k} = ?" for k in DETAIL_FIELDS) + " WHERE id = ?",
                               (name, uid, category, active, site_id, reg, *(details[k] for k in DETAIL_FIELDS),
                                emp_id))
                    db.execute("DELETE FROM unknown_scans WHERE tag_uid = ?", (uid,))
                    db.commit()
                    new = {"name": name, "tag_uid": uid, "category": category, "active": active, "location_id": site_id,
                           "reg_no": reg, **details}
                    changes = {k: [emp[k], v] for k, v in new.items() if emp[k] != v}
                    if changes:
                        audit("employee_updated", "employees", emp_id, changes, site_id=site_id)
                    flash("Saved.", "ok")
                    return redirect(done)
                except sqlite3.IntegrityError:
                    flash(f"Tag {uid} is already assigned to someone else.", "error")
        inline = request.method == "GET" and request.args.get("inline") == "1"
        inline_back = security.safe_path(request.args.get("back", "")) if inline else None
        return render_template("admin/_employee_editor.html" if inline else "admin/employee_edit.html",
                               emp=emp, now_ts=fmt(now()),
                               inline_back=f"{inline_back}#emp-{emp_id}" if inline_back else None,
                               idp=f"e{emp_id}-" if inline else "",
                               movement_plans=movement.plans_for(emp_id) if emp["category"] in RESIDENT_CATEGORIES
                               else [],
                               transfers=people.transfers(emp_id), archive_blocker=people.archive_blocker(emp),
                               form=request.form if request.method == "POST" else None)

    @app.post("/admin/unknown/<uid>/dismiss")
    @admin_required
    def dismiss_unknown(uid):
        get_db().execute("DELETE FROM unknown_scans WHERE tag_uid = ?", (uid,))
        get_db().commit()
        audit("tag_dismissed", "unknown_scans", uid)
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
        audit_seen("tests_viewed", "punches", "", {"employee_id": emp_id, "start": start, "end": end})
        return render_template(
            "admin/logs.html",
            punches=clock.query_punches(emp_id, start, end, limit=2000, category=cat, results=results,
                                        site_id=sites.current_site_id(), include_voided=True),
            report=clock.hours_report(emp_id, start, end, category=cat, site_id=sites.current_site_id()),
            employees=_people(),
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
        elif not sites.in_scope(sites.employee_site(emp_id)) or sites.employee_site(emp_id) is None:
            flash("That person isn't at the site you're viewing.", "error")
        else:
            cur = get_db().execute(
                "INSERT INTO punches (employee_id, direction, ts, source, created_by) VALUES (?, ?, ?, 'manual', ?)",
                (emp_id, direction, ts, actor_name()))
            get_db().commit()
            audit("punch_added", "punches", cur.lastrowid, {"employee_id": emp_id, "direction": direction, "ts": ts},
                  site_id=sites.employee_site(emp_id))
            flash("Manual punch added.", "ok")
        return redirect(request.referrer or url_for("logs"))

    @app.post("/admin/punches/<int:punch_id>/void")
    @admin_required
    def void_punch(punch_id):
        """Scans are never deleted. A wrong one is voided with a reason and stays on record,
        struck through, but no longer counts toward hours, Onsite now or the ETA Log."""
        row = get_db().execute("SELECT * FROM punches WHERE id = ?", (punch_id,)).fetchone()
        if row is None:
            abort(404)
        site = sites.employee_site(row["employee_id"])
        sites.require(site)
        reason = request.form.get("reason", "").strip()[:300]
        if row["voided_at"]:
            flash("That scan is already voided.", "error")
        elif not reason:
            flash("Give a reason for voiding the scan.", "error")
        else:
            get_db().execute("UPDATE punches SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), actor_name(), reason, punch_id))
            get_db().commit()
            audit("punch_voided", "punches", punch_id, {"reason": reason, "ts": row["ts"],
                                                        "direction": row["direction"]}, site_id=site)
            flash("Scan voided. It stays in the log, struck through.", "ok")
        return redirect(request.referrer or url_for("logs"))

    @app.get("/admin/export.csv")
    @admin_required
    def export_csv():
        emp_id, start, end, cat = _filters()
        sid = sites.current_site_id()
        site_names = sites.names()
        kind = request.args.get("kind", "punches")
        buf = io.StringIO()
        w = ReadableCSV(buf)
        if kind == "hours":
            w.writerow(["Name", "Category", "Onsite", "Offsite", "Hours", "Note"])
            for r in clock.hours_report(emp_id, start, end, category=cat, site_id=sid):
                label = CATEGORY_LABELS.get(r["category"], r["category"])
                for s in r["shifts"]:
                    note = "Missing Offsite" if s["missing_out"] else ("Still Onsite" if s.get("open") else "")
                    w.writerow([r["name"], label, s["in"], s["out"] or "", f"{s['seconds'] / 3600:.2f}", note])
                w.writerow([r["name"], label, "", "Total", f"{r['total_seconds'] / 3600:.2f}", ""])
        else:
            w.writerow(["Record #", "Name", "Category", "Badge", "Onsite/Offsite", "Date And Time", "Source",
                        "Breathalyzer (BA)", "Urinalysis (UA)", "Tests Recorded By", "Tests Recorded At",
                        "Home Site", "Scanned At Site", "Voided At", "Voided By", "Void Reason"])
            for p in reversed(clock.query_punches(emp_id, start, end, category=cat, results=_results_filter(),
                                                  site_id=sid, include_voided=True)):
                w.writerow([p["id"], p["name"], CATEGORY_LABELS.get(p["category"], p["category"]),
                            p["tag_uid"], DIRECTION_LABELS[p["direction"]], p["ts"], {"rfid": "Badge Scan", "manual": "Manual Entry"}.get(p["source"], p["source"]),
                            TEST_RESULTS.get(p["ba_result"], ""), TEST_RESULTS.get(p["ua_result"], ""),
                            p["tests_by"] or "", p["tests_at"] or "",
                            site_names.get(p["home_site"], ""), site_names.get(p["location_id"], ""),
                            p["voided_at"] or "", p["voided_by"] or "", p["void_reason"] or ""])
        res = _results_filter() if kind != "hours" else ""
        name = (f"timeclock-{kind}-{cat + '-' if cat else ''}{res.replace('_', '-') + '-' if res else ''}"
                f"{start or 'all'}-to-{end or 'all'}.csv")
        audit("export", "punches", "", {"file": name, "kind": kind, "employee": emp_id, "category": cat})
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    sites.register(app, admin_required)
    kiosks.register(app, admin_required)
    movement.register(app, staff_required, _current_staff)
    eta.register(app, _current_staff)
    logbook.register(app, staff_required, _current_staff)
    homedetention.register(app, staff_required, _current_staff)
    photos.register(app, admin_required, staff_required)
    incidents.register(app, staff_required, _current_staff)
    accountability.register(app, staff_required, _current_staff)
    call_log.register(app, staff_required, admin_required)
    beds.register(app, staff_required, _current_staff)
    visitors.register(app, staff_required, admin_required)
    reports.register(app, _current_staff)
    medications.register(app, staff_required, _current_staff)
    mar.register(app, staff_required, _current_staff)
    verifications.register(app, staff_required, _current_staff)
    native.register(app)
    menu.register(app, _current_staff)

    return app


def _set_staff_login(emp):
    back = redirect(security.safe_back(url_for("edit_employee", emp_id=emp["id"])))
    if emp["category"] not in STAFF_CATEGORIES:
        flash("Only Administrative, Case Managers and Security Monitors can have a Staff Log login.", "error")
        return back
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or any(ch.isspace() for ch in username):
        flash("Enter a username with no spaces.", "error")
        return back
    if security.username_taken(username, "employees", emp["id"]):
        flash(f"The username {username!r} is already taken.", "error")
        return back
    if not password and not emp["password_hash"]:
        flash("Set a password.", "error")
        return back
    problem = password and security.password_problem(password, username, emp["name"],
                                                      current_app.config["PASSWORD_MIN_LENGTH"])
    if problem:
        flash(problem, "error")
        return back
    db = get_db()
    try:
        if password:
            # A password set by an admin is temporary: they choose their own at first sign-in.
            db.execute("""UPDATE employees SET username = ?, password_hash = ?, must_change_password = 1,
                          failed_attempts = 0, locked_until = NULL, password_changed_at = ? WHERE id = ?""",
                       (username, hash_password(password), fmt(now()), emp["id"]))
        else:
            db.execute("UPDATE employees SET username = ? WHERE id = ?", (username, emp["id"]))
        db.commit()
        if password:
            security.end_sessions("employees", emp["id"])
    except sqlite3.IntegrityError:
        flash(f"The username {username!r} is already taken.", "error")
        return back
    audit("staff_login_set", "employees", emp["id"], {"username": username, "password_set": bool(password)},
          site_id=emp["location_id"])
    flash(f"Staff Log login saved for {emp['name']} (username: {username})."
          + (" They'll choose their own password when they first sign in." if password else ""), "ok")
    return back


def _cloudflare_client(wsgi_app):
    """Behind a Cloudflare Tunnel, take the visitor's address from CF-Connecting-IP.

    waitress drops X-Forwarded-For unless it's told to trust a proxy, so without this every request
    looks like it came from 127.0.0.1. Cloudflare sets CF-Connecting-IP itself (a visitor's own value
    is replaced), and it's only believed on connections from this computer, which is where the
    tunnel connects from."""
    def middleware(environ, start_response):
        cf = environ.get("HTTP_CF_CONNECTING_IP", "").strip()
        if cf and environ.get("REMOTE_ADDR") in ("127.0.0.1", "::1"):
            try:
                environ["REMOTE_ADDR"] = str(ipaddress.ip_address(cf))
            except ValueError:
                pass
        return wsgi_app(environ, start_response)
    return middleware


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def _instance_folder():
    folder = os.environ.get("TIMECLOCK_INSTANCE", "").strip()
    return os.path.abspath(folder) if folder else None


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
