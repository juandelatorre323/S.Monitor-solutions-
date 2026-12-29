"""Plain-language summaries of audit log details, for the Audit Log page.

The audit log stores each entry's details as JSON, exactly as recorded (and the CSV export keeps
it that way, so the hash chain can be checked). On screen we show short "Label: value" pieces
instead: names instead of ID numbers, readable dates and times, Yes/No, and "old → new" for changes.
"""
import json
import re
from datetime import datetime

from .db import CATEGORY_LABELS, SECONDARY_TYPES, SEXES, TEST_RESULTS, height_text

LABELS = {
    "employee_id": "Person", "resident": "Resident", "tag_uid": "Tag", "reg_no": "Register no.",
    "ts": "Time", "at": "Time", "ba": "BA", "ua": "UA", "eta": "ETA", "plan_id": "Movement plan",
    "location_id": "Site", "site_id": "Site", "kind": "Type", "ok": "All intact", "rows": "Entries checked",
    "first_bad_id": "First altered entry", "first_admin": "First admin", "contact_phone": "Contact phone",
    "depart_time": "Leaves", "return_time": "Back by", "plan_date": "Date", "location_result": "Location check",
    "contact_result": "Contact", "dob": "Date of birth", "height_in": "Height",
    "weight_lb": "Weight", "eye_color": "Eyes", "hair_color": "Hair", "marks": "Scars, marks, tattoos",
    "bytes": "Size", "transport": "Transportation", "uid": "Tag", "record": "Record",
}
# Stored codes shown as words.
CODES = {**TEST_RESULTS, **CATEGORY_LABELS, **{k: t["label"] for k, t in SECONDARY_TYPES.items()},
         "official_call": "Official Call",
         "VERIFIED": "Verified", "UNVERIFIED": "Not verified", "REACHED": "Successful call", "NO_CONTACT": "Unsuccessful call",
         "CLEAR": "Clear", "FOUND": "Contraband found", "IN": "Onsite", "OUT": "Offsite",
         "call_in": "Resident call-in", "check_in": "Monitor check-in", "onsite": "Onsite", "offsite": "Offsite"}
_TS = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?$")
_DATE = re.compile(r"^\d{4}-\d\d-\d\d$")
_CODE = re.compile(r"^[A-Z][A-Z_]+$")
MAX_TEXT = 140
# Shown first, in this order; everything else follows in the order it was stored.
FIRST = ["employee_id", "resident", "name", "username", "kind", "type", "status", "result", "ts", "at",
         "plan_date", "start", "end", "reason"]


def label(key):
    if key in LABELS:
        return LABELS[key]
    key = re.sub(r"_id$", "", key)
    return key.replace("_", " ").capitalize()


def value(key, v, names):
    """One value as short readable text ('' for nothing)."""
    if v is None or v == "" or v == [] or v == {}:
        return "—"
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if key in ("employee_id",) and isinstance(v, int):
        return names["people"].get(v, f"#{v}")
    if key in ("location_id", "site_id") and isinstance(v, int):
        return names["sites"].get(v, f"#{v}")
    if key in ("plan_id", "record") and isinstance(v, int):
        return f"#{v}"
    if key == "height_in" and isinstance(v, int):
        return height_text(v)
    if key == "weight_lb" and isinstance(v, int):
        return f"{v} lb"
    if key == "sex" and v in SEXES:
        return SEXES[v]
    if key == "bytes" and isinstance(v, int):
        return f"{v / 1024 / 1024:.1f} MB" if v >= 1024 * 1024 else f"{max(1, v // 1024)} KB"
    if key == "active" and v in (0, 1):
        return "Active" if v else "Inactive"
    if isinstance(v, (list, dict)):
        if isinstance(v, dict):
            return ", ".join(f"{label(k)} {value(k, x, names)}" for k, x in v.items() if x not in (None, ""))
        if all(isinstance(x, dict) for x in v):
            return f"{len(v)} item{'s' if len(v) != 1 else ''}"
        return ", ".join(value(key, x, names) for x in v)
    s = str(v)
    if s in CODES:
        return CODES[s]
    if _TS.match(s):
        return datetime.fromisoformat(s).strftime("%b %d %H:%M")
    if _DATE.match(s):
        return datetime.strptime(s, "%Y-%m-%d").strftime("%b %d, %Y")
    if _CODE.match(s):
        return s.replace("_", " ").capitalize()
    return s if len(s) <= MAX_TEXT else s[:MAX_TEXT - 1] + "…"


def describe(details, names):
    """List of (label, text) pieces for one audit entry's details. An entry this can't make sense
    of is shown as it was stored, so the page never fails over one odd record."""
    try:
        return _describe(details, names)
    except Exception:
        text = str(details)
        return [("", text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…")]


def _describe(details, names):
    if not details:
        return []
    try:
        d = json.loads(details)
    except (ValueError, TypeError):
        return [("", details if len(details) <= MAX_TEXT else details[:MAX_TEXT - 1] + "…")]
    if not isinstance(d, dict):
        return [("", value("", d, names))]

    def pair(v):
        return isinstance(v, list) and len(v) == 2

    if isinstance(d.get("changes"), dict):                  # {"changes": {field: [old, new]}, ...}
        changed = {k for k, v in d["changes"].items() if pair(v)}
        d = {**{k: v for k, v in d.items() if k != "changes"}, **d["changes"]}
    elif d and all(pair(v) for v in d.values()):            # the whole entry is {field: [old, new]}
        changed = set(d)
    else:
        changed = set()
    before = d.pop("before", None) if isinstance(d.get("before"), dict) else None
    out = []
    if "from" in d and "to" in d:                           # a status change
        out.append(("Status", f"{value('status', d.pop('from'), names)} → {value('status', d.pop('to'), names)}"))
    keys = sorted(d, key=lambda k: FIRST.index(k) if k in FIRST else len(FIRST))
    for k in keys:
        v = d[k]
        if k not in changed and (before is None or k not in before) and v in (None, "", [], {}):
            continue                                        # nothing recorded: leave it out
        if before is not None and k in before and before[k] != v:
            out.append((label(k), f"{value(k, before[k], names)} → {value(k, v, names)}"))
        elif k in changed:
            old, new = v
            if isinstance(old, list) or isinstance(new, list):   # e.g. itinerary stops
                out.append((label(k), "changed"))
            else:
                out.append((label(k), f"{value(k, old, names)} → {value(k, new, names)}"))
        else:
            out.append((label(k), value(k, v, names)))
    return out
