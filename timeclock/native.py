"""Working together with the iOS app (ios/).

The iOS app opens this web app in a web view and adds "SMonitorApp/<version>" to its user
agent. With that:
- Pages know they're in the app (`in_app`, `app_version`) and the <html> element gets the
  `in-app` class, so browser-only hints are hidden.
- The audit log records which entries were made from the app ("iOS app 1.2" after the address).
- GET /app/config tells the app the oldest version this server supports (MIN_APP_VERSION).
  The app checks it at launch, and pages show a banner if the app is older.
- GET /.well-known/apple-app-site-association lets links to this site (in email, texts, etc.)
  open in the app, once IOS_APP_ID is set (TEAMID.bundle.id).
"""
import re

from flask import abort, current_app, jsonify, request

from .db import fmt, now

_UA = re.compile(r"SMonitorApp/(\d+(?:\.\d+){0,2})")


def app_version():
    """The iOS app's version if this request comes from it, else None."""
    m = _UA.search(request.headers.get("User-Agent", "")) if request else None
    return m.group(1) if m else None


def _parts(version):
    return tuple(int(p) for p in (version or "0").split(".")) + (0, 0, 0)


def is_outdated(version, minimum):
    return bool(version) and _parts(version)[:3] < _parts(minimum)[:3]


def client_label():
    """Text added after the address in the audit log, e.g. "iOS app 1.0"."""
    v = app_version()
    return f"iOS app {v}" if v else ""


def register(app):
    @app.context_processor
    def _native_ctx():
        v = app_version()
        return {"in_app": bool(v), "app_version": v,
                "app_outdated": is_outdated(v, current_app.config["MIN_APP_VERSION"])}

    @app.get("/app/config")
    def app_config():
        """Read by the iOS app at launch. Holds nothing private: it's reachable before sign-in."""
        cfg = current_app.config
        v = app_version()
        return jsonify({
            "name": cfg["COMPANY_NAME"],
            "min_app_version": cfg["MIN_APP_VERSION"],
            "app_version": v,
            "supported": not is_outdated(v, cfg["MIN_APP_VERSION"]),
            "update_message": "This version of the S.Monitor app is no longer supported. Open TestFlight and "
                              "install the latest build.",
            "server_time": fmt(now()),
        })

    @app.get("/.well-known/apple-app-site-association")
    def apple_app_site_association():
        """Universal links: links to this site open in the iOS app instead of Safari."""
        ids = [i.strip() for i in current_app.config["IOS_APP_ID"].split(",") if i.strip()]
        if not ids:
            abort(404)
        # Everything except API endpoints and file exports, which should stay in the browser.
        components = [{"/": "/api/*", "exclude": True}, {"/": "*.csv", "exclude": True},
                      {"/": "/.well-known/*", "exclude": True}, {"/": "*"}]
        resp = jsonify({"applinks": {"details": [{"appIDs": ids, "components": components}]},
                        "webcredentials": {"apps": ids}})
        resp.mimetype = "application/json"
        return resp
