"""The menu, the "What Do You Need To Do?" buttons, the How Do I page, the privacy policy and the terms.

The first three are built from the lists below, so wording is changed in one place. Each item names who
sees it: the same rule the page itself uses, so nobody is offered a page they can't open. Hiding an
item is only a convenience; every page still checks access itself.
"""
from flask import redirect, render_template, request, session, url_for

from . import sites
from .eta import ETA_CATEGORIES
from .reports import REPORT_CATEGORIES

# (page, name, what it's for, who sees it). Who: "" everyone signed in, or a key of _access().
# A section with a single item the person can see becomes a plain link.
MENU = [
    ("People", [
        ("residents_list", "Residents", "Details, badges and photos", "residents"),
        ("employees", "Employees", "Staff, their badges and logins", "employees"),
        ("visitor_log", "Visitor Log", "Sign visitors in and out", ""),
    ]),
    ("Daily Logs", [
        ("staff_log", "Staff Log", "Badge scans, BA/UA results and searches", ""),
        ("logbook", "Log Book", "Notes on what happened during the shift", ""),
        ("call_log", "Call Log", "Calls about where a resident is", ""),
        ("incident_list", "Incident Reports", "File or read a report", ""),
        ("logs", "Logs & Hours", "Every scan, hours worked and exports", "admin"),
    ]),
    ("Whereabouts", [
        ("accountability", "Accountability", "Head counts and missing residents", ""),
        ("eta_log", "ETA Log", "Who is out, and who is late back", "eta"),
        ("movement_list", "Movement Plans", "Where residents may go, and when", ""),
        ("verifications", "Verifications", "Checks on homes and jobs", ""),
        ("beds", "Beds And Rooms", "Who sleeps where", ""),
    ]),
    ("Medications", [("medications", "Medications", "", "")]),
    ("Reports", [("reports", "Reports", "", "reports")]),
    ("Settings", [
        ("locations", "Sites", "Facilities and head count times", "admin"),
        ("kiosk_devices", "Kiosks", "Screens allowed to take badge scans", "admin"),
        ("admin_users", "Admins", "Admin accounts", "admin"),
        ("audit_log", "Audit Log", "Who did what, and when", "admin"),
    ]),
]

# Buttons on the start pages: (page, #place on it, query, name, what happens, who sees it).
TASKS = [
    ("staff_log", "entries", {"type": "scan"}, "Record BA Or UA", "Tick the result beside the scan", ""),
    ("staff_log", "search-form", {}, "Log A Search", "Vehicle, pat down or bag", ""),
    ("accountability", "", {}, "Do A Head Count", "See who is due and start", ""),
    ("mar", "", {}, "Record Medication", "Today's doses", ""),
    ("call_log", "call-form", {}, "Log A Call", "Calls about a resident", ""),
    ("visitor_log", "visitor-form", {}, "Sign In A Visitor", "Or sign one out", ""),
    ("logbook", "lb-form", {}, "Write In The Log Book", "Shift notes", ""),
    ("eta_log", "", {}, "See Who Is Late", "Residents out right now", "eta"),
    ("incident_new", "", {}, "Report An Incident", "Fill in the report", ""),
    ("case_new", "", {}, "Resident Missing", "Start the search steps", ""),
]

# How Do I: (id, question, steps, page to open, its button, who sees it).
HELP = [
    ("badge", "Check someone in or out?", [
        "Hold the badge to the reader at the kiosk: once when they arrive, once when they leave.",
        "Green means they are now onsite. Blue means they are now offsite.",
        "If the badge won't read, type its number in the box under Scan Badge and press Submit."],
     "kiosk", "Open The Kiosk", ""),
    ("tests", "Record a BA or UA result?", [
        "Open the Staff Log and find the resident's scan.",
        "Tick Positive or Negative. It saves right away.",
        "A UA also needs a second staff member: open Needs second staff, pick them, and have them enter their "
        "own badge or password."],
     "staff_log", "Open The Staff Log", ""),
    ("search", "Log a vehicle search, pat down or bag check?", [
        "Open the Staff Log and go to Log A Search.",
        "Pick the resident, tick what you did and tick the result.",
        "Press Log Entry."],
     "staff_log", "Open The Staff Log", ""),
    ("count", "Do a head count?", [
        "Open Accountability and press Start Count.",
        "See each resident in person, then tick Present, or Out, authorized if they're away with permission.",
        "Tick Unaccounted for anyone you can't confirm. Saving then opens a case and an incident report for them.",
        "Press Save Count."],
     "accountability", "Open Accountability", ""),
    ("call", "Log a phone call?", [
        "Open the Call Log and pick the type of call.",
        "Pick the resident and fill in who you spoke with.",
        "Tick the result, then log it."],
     "call_log", "Open The Call Log", ""),
    ("visitor", "Sign a visitor in or out?", [
        "Open the Visitor Log and fill in Sign In A Visitor. Check their ID.",
        "When they leave, find them under Here Now and press Sign Out."],
     "visitor_log", "Open The Visitor Log", ""),
    ("medication", "Record a medication dose?", [
        "Open the Med Log. Each resident's doses for the day are listed by time.",
        "Press the dose that is due.",
        "Choose Taken, Refused, Held or Not available, and press Record."],
     "mar", "Open The Med Log", ""),
    ("late", "Find out who is late back?", [
        "Open the ETA Log. Anyone late is marked Overdue in red.",
        "Once you've confirmed where they are, tick Verified.",
        "To give more time, press Extend and write the reason.",
        "If you can't find them, press Report Unaccounted."],
     "eta_log", "Open The ETA Log", "eta"),
    ("missing", "Report a missing resident?", [
        "Open Report Unaccounted Resident, fill in the form and press Open Case.",
        "The case then lists the search and notification steps in order. Tick them off as you go."],
     "case_new", "Report A Missing Resident", ""),
    ("incident", "Report an incident?", [
        "Open the incident report and fill in what happened, where and when.",
        "Tick the residents involved and who was notified.",
        "Press File Incident Report."],
     "incident_new", "Start An Incident Report", ""),
    ("mistake", "Fix a mistake?", [
        "Wrong BA, UA, search or call result: tick the other box.",
        "Wrong medication dose: press Void beside it, write why, then record it again.",
        "Anything else: ask an admin. Log entries are never deleted. The admin voids the wrong one, and you enter "
        "it again."],
     None, "", ""),
    ("add-resident", "Add a new resident?", [
        "Open Residents and fill in Add Resident.",
        "Click the Tag ID box and tap the new badge on the reader.",
        "Pick the category and press Add."],
     "residents_list", "Open Residents", "employees"),
    ("add-employee", "Add a new employee?", [
        "Open Employees and fill in Add Employee.",
        "Click the Tag ID box and tap the new badge on the reader, then press Add.",
        "To sign in, they also need a Staff Log login, which an admin creates from their Edit button."],
     "employees", "Open Employees", "employees"),
    ("unknown", "Register a badge nobody owns yet?", [
        "Open the Dashboard. Badges that were scanned but belong to nobody are under Unregistered Tags.",
        "Press Add As Staff or Add As Resident and fill in the name."],
     "dashboard", "Open The Dashboard", "admin"),
    ("kiosk", "Set up a kiosk screen?", [
        "Sign in as an admin on the kiosk screen itself, not on your own computer.",
        "Open Kiosks, give the screen a name and press Approve This Device.",
        "Log out, then open the kiosk page."],
     "kiosk_devices", "Open Kiosks", "admin"),
]

WORDS = [
    ("Onsite / Offsite", "In the building / out of the building, going by the last badge scan."),
    ("Badge, tag or Tag ID", "The same thing: the card a person taps, and the number stored on it."),
    ("BA", "Breathalyzer Analysis, a breath test for alcohol."),
    ("UA", "Urinalysis, a urine test for drugs."),
    ("ETA", "The time a resident is expected back."),
    ("Movement plan", "Approval for a resident to go somewhere, with the times they leave and return."),
    ("Unaccounted", "A resident nobody can see or confirm the whereabouts of."),
    ("In House Resident", "A resident who lives at the facility."),
    ("Home Detention Resident", "A resident who lives at an approved home and checks in by phone."),
    ("Reg. #", "A resident's federal register number, such as 12345-678."),
    ("PRN", "A medication taken only when needed, not at set times."),
    ("Void", "Cross out a wrong entry. It stays in the record with the reason."),
]


PRIVACY_UPDATED = "December 18, 2026"        # change with the wording of templates/privacy.html
TERMS_UPDATED = "December 18, 2026"          # change with the wording of templates/terms.html


def register(app, current_staff):

    def access():
        """What the person signed in can open, by the same rules the pages use."""
        staff, admin = current_staff(), bool(session.get("admin"))
        category = staff["category"] if staff else ""
        return {"": bool(staff or admin), "admin": admin,
                "residents": sites.resident_editor(), "employees": sites.employee_adder(),
                "eta": admin or category in ETA_CATEGORIES,
                "reports": admin or category in REPORT_CATEGORIES}

    def sections():
        """The menu for this person, with the page they're on marked."""
        can = access()
        out = []
        for title, items in MENU:
            seen = [{"url": url_for(page), "name": name, "hint": hint, "on": False}
                    for page, name, hint, who in items if can[who]]
            if seen:
                out.append({"title": title, "links": seen, "on": False})
        # The longest matching address wins: /logbook/incidents/3 is Incident Reports, not Log Book.
        path = request.path
        best = max(((len(i["url"]), s, i) for s in out for i in s["links"]
                    if path == i["url"] or path.startswith(i["url"] + "/")), key=lambda m: m[0], default=None)
        if best:
            best[1]["on"] = best[2]["on"] = True
        return out

    def tasks():
        can = access()
        return [{"url": url_for(page, **query) + (f"#{place}" if place else ""), "name": name, "hint": hint,
                 "urgent": page == "case_new"}
                for page, place, query, name, hint, who in TASKS if can[who]]

    @app.context_processor
    def _menu_ctx():
        return {"menu_sections": sections, "start_tasks": tasks}

    @app.get("/help")
    def how_do_i():
        can = access()
        if not can[""]:
            return redirect(url_for("login", next=request.path))
        topics = [{"id": key, "question": q, "steps": steps, "url": url_for(page) if page else None, "button": button}
                  for key, q, steps, page, button, who in HELP if can[who]]
        return render_template("help.html", topics=topics, words=WORDS)

    @app.get("/privacy")
    def privacy():
        """Public: people read it before signing in, and app stores link to it."""
        return render_template("privacy.html", updated=PRIVACY_UPDATED, contact=app.config["PRIVACY_CONTACT"],
                               idle=app.config["SESSION_IDLE_MINUTES"])

    @app.get("/terms")
    def terms():
        """Public, like the privacy policy."""
        return render_template("terms.html", updated=TERMS_UPDATED, contact=app.config["PRIVACY_CONTACT"])
