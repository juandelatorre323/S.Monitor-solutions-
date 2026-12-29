"""SQLite storage for employees, punches and unknown tag scans."""
import csv
import hashlib
import re
import sqlite3
from datetime import datetime

from flask import current_app, g

# (key stored in the database, label shown to people), in display order.
CATEGORIES = [
    ("administrative", "Administrative / Case Managers"),
    ("security_monitor", "Security Monitors"),
    ("in_house_resident", "In House Residents"),
    ("home_detention_resident", "Home Detention Residents"),
]
CATEGORY_LABELS = dict(CATEGORIES)

# Punches are stored as IN/OUT; people see them as Onsite/Offsite.
DIRECTION_LABELS = {"IN": "Onsite", "OUT": "Offsite"}
DEFAULT_CATEGORY = CATEGORIES[0][0]

# Administrative / Case Managers used to be two categories; they are now one, stored as
# "administrative". Databases from before the merge are moved over in init_db.
MERGED_CATEGORIES = {"case_manager": "administrative"}

# Categories whose members can be given a login to the read-only Staff Log.
STAFF_CATEGORIES = ("administrative", "security_monitor")

# Physical description kept on each resident's record (edited on the person's page).
SEXES = {"M": "Male", "F": "Female"}
EYE_COLORS = ["Black", "Blue", "Brown", "Gray", "Green", "Hazel", "Maroon", "Multicolored", "Pink", "Unknown"]
HAIR_COLORS = ["Bald", "Black", "Blond", "Brown", "Gray", "Red / auburn", "Sandy", "White", "Dyed / other", "Unknown"]
DETAIL_FIELDS = ("dob", "sex", "height_in", "weight_lb", "eye_color", "hair_color", "marks")

# Categories whose scans carry Breathalyzer (BA) and Urinalysis (UA) results.
RESIDENT_CATEGORIES = ("in_house_resident", "home_detention_resident")
TEST_TYPES = {"ba": "Breathalyzer Analysis (BA)", "ua": "Urinalysis (UA)"}
TEST_RESULTS = {"POS": "Positive", "NEG": "Negative"}

# Secondary Log entry types for residents. Each has two mutually exclusive check boxes;
# "flag" is the result highlighted in red. Edit labels here to change what staff see.
# Official calls have their own Call Log (call_log.py).
SECONDARY_TYPES = {
    "vehicle_search": {"label": "Vehicle Search",
                       "results": {"CLEAR": "Clear", "FOUND": "Contraband found"}, "flag": "FOUND"},
    "pat_down": {"label": "Pat Down",
                 "results": {"CLEAR": "Clear", "FOUND": "Contraband found"}, "flag": "FOUND"},
    "bag_check": {"label": "Bag Check",
                  "results": {"CLEAR": "Clear", "FOUND": "Contraband found"}, "flag": "FOUND"},
}

# Search types that need the names of the staff who did the search ("Searched By").
NEEDS_SEARCHER = ("vehicle_search",)

SCHEMA = """
-- Sites (locations) using the app. Every person belongs to one site.
CREATE TABLE IF NOT EXISTS locations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    code        TEXT NOT NULL UNIQUE,         -- used in the kiosk link: /kiosk/<code>
    address     TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS employees (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    tag_uid     TEXT NOT NULL UNIQUE,
    category    TEXT NOT NULL DEFAULT 'administrative',
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS punches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    direction   TEXT NOT NULL CHECK (direction IN ('IN', 'OUT')),
    ts          TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'rfid'
);
CREATE INDEX IF NOT EXISTS idx_punches_emp_ts ON punches(employee_id, ts);
CREATE INDEX IF NOT EXISTS idx_punches_ts ON punches(ts);

CREATE TABLE IF NOT EXISTS secondary_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    ts          TEXT NOT NULL,
    result      TEXT,
    note        TEXT NOT NULL DEFAULT '',
    created_by  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_by  TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_secondary_ts ON secondary_log(ts);

CREATE TABLE IF NOT EXISTS movement_plans (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    plan_date     TEXT NOT NULL,             -- YYYY-MM-DD
    depart_time   TEXT NOT NULL,             -- HH:MM, 24-hour
    return_time   TEXT NOT NULL,             -- HH:MM, 24-hour
    destination   TEXT NOT NULL,
    address       TEXT NOT NULL DEFAULT '',
    purpose       TEXT NOT NULL,
    transport     TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    notes         TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'PENDING',
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_by    TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_movement_date ON movement_plans(plan_date, depart_time);

-- Requests to attend religious services. Each one has its own movement plan (purpose
-- "Religious services"), which carries the date, leave and return times and the status, so the
-- ETA Log picks it up like any other plan. The service is verified by staff on return; that
-- can be recorded once and never changed.
CREATE TABLE IF NOT EXISTS religious_requests (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id           INTEGER NOT NULL UNIQUE REFERENCES movement_plans(id),
    employee_id       INTEGER NOT NULL REFERENCES employees(id),
    reg_no            TEXT NOT NULL DEFAULT '',
    church            TEXT NOT NULL,
    phone             TEXT NOT NULL DEFAULT '',
    address           TEXT NOT NULL DEFAULT '',
    city_state_zip    TEXT NOT NULL DEFAULT '',
    transport         TEXT NOT NULL,
    with_whom         TEXT NOT NULL DEFAULT '',
    service_start     TEXT NOT NULL,          -- HH:MM
    resident_signed   INTEGER NOT NULL DEFAULT 0,
    notes             TEXT NOT NULL DEFAULT '',
    approved_by       TEXT,
    approved_at       TEXT,
    verified_by       TEXT,
    verified_at       TEXT,
    bulletin_returned INTEGER,
    verify_note       TEXT NOT NULL DEFAULT '',
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_by        TEXT,
    updated_at        TEXT
);
CREATE INDEX IF NOT EXISTS idx_religious_emp ON religious_requests(employee_id);
CREATE TRIGGER IF NOT EXISTS religious_no_delete BEFORE DELETE ON religious_requests
    BEGIN SELECT RAISE(ABORT, 'Religious service requests are cancelled, never deleted.'); END;
CREATE TRIGGER IF NOT EXISTS religious_verified_once BEFORE UPDATE ON religious_requests
    WHEN OLD.verified_at IS NOT NULL
    BEGIN SELECT RAISE(ABORT, 'A verified religious service request can''t be changed.'); END;

-- Multi-stop movement plans: the paper "Movement Plan - Request and Approval" form. Each
-- itinerary has its own movement plan (leave = departing the facility, return = arriving
-- back), so the ETA Log tracks it. Stops are listed in order between the two facility rows.
CREATE TABLE IF NOT EXISTS itineraries (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id             INTEGER NOT NULL UNIQUE REFERENCES movement_plans(id),
    employee_id         INTEGER NOT NULL REFERENCES employees(id),
    reg_no              TEXT NOT NULL DEFAULT '',
    transport           TEXT NOT NULL,
    resident_ack        INTEGER NOT NULL DEFAULT 0,   -- conditions statement acknowledged
    ack_recorded_by     TEXT,
    ack_at              TEXT,
    pd_exception        INTEGER NOT NULL DEFAULT 0,   -- community time without returning after work
    pd_name             TEXT NOT NULL DEFAULT '',
    pd_reason           TEXT NOT NULL DEFAULT '',
    approved_by         TEXT,
    approved_at         TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_by          TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_itineraries_emp ON itineraries(employee_id);
CREATE TRIGGER IF NOT EXISTS itineraries_no_delete BEFORE DELETE ON itineraries
    BEGIN SELECT RAISE(ABORT, 'Movement plan requests are cancelled, never deleted.'); END;

CREATE TABLE IF NOT EXISTS itinerary_stops (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    itinerary_id  INTEGER NOT NULL REFERENCES itineraries(id),
    seq           INTEGER NOT NULL,
    arrive        TEXT NOT NULL,          -- HH:MM
    depart        TEXT NOT NULL,          -- HH:MM
    purpose       TEXT NOT NULL,          -- JS / W / S / V / CT / M / P
    name          TEXT NOT NULL,
    address       TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    comments      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_itinerary_stops ON itinerary_stops(itinerary_id, seq);

-- Calls from the resident while out ("I will call the facility and notify staff of all
-- location changes"). Append-only.
CREATE TABLE IF NOT EXISTS itinerary_calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    itinerary_id  INTEGER NOT NULL REFERENCES itineraries(id),
    called_at     TEXT NOT NULL,
    location      TEXT NOT NULL,
    on_plan       INTEGER NOT NULL DEFAULT 1,
    note          TEXT NOT NULL DEFAULT '',
    by_name       TEXT NOT NULL,
    recorded_at   TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS itinerary_calls_no_update BEFORE UPDATE ON itinerary_calls
    BEGIN SELECT RAISE(ABORT, 'Call-ins are append-only.'); END;
CREATE TRIGGER IF NOT EXISTS itinerary_calls_no_delete BEFORE DELETE ON itinerary_calls
    BEGIN SELECT RAISE(ABORT, 'Call-ins are append-only.'); END;

-- Home Detention Accountability Movement Plans: leave home, up to 12 stops, back home. Each
-- has its own movement plan. It must be approved before the resident leaves; after that,
-- changes are only made when the resident calls for approval before moving, and each one is
-- kept in hd_changes with the plan before and after.
CREATE TABLE IF NOT EXISTS hd_plans (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id             INTEGER NOT NULL UNIQUE REFERENCES movement_plans(id),
    employee_id         INTEGER NOT NULL REFERENCES employees(id),
    reg_no              TEXT NOT NULL DEFAULT '',
    transport           TEXT NOT NULL,            -- comma-separated, all that apply
    home_address        TEXT NOT NULL,
    home_phone          TEXT NOT NULL DEFAULT '',
    resident_signed     INTEGER NOT NULL DEFAULT 0,
    signed_recorded_by  TEXT,
    signed_at           TEXT,
    approved_by         TEXT,
    approved_at         TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_by          TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_hd_plans_emp ON hd_plans(employee_id);
CREATE TRIGGER IF NOT EXISTS hd_plans_no_delete BEFORE DELETE ON hd_plans
    BEGIN SELECT RAISE(ABORT, 'Home detention plans are cancelled, never deleted.'); END;

CREATE TABLE IF NOT EXISTS hd_stops (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    hd_id     INTEGER NOT NULL REFERENCES hd_plans(id),
    seq       INTEGER NOT NULL,
    arrive    TEXT NOT NULL,
    depart    TEXT NOT NULL,
    location  TEXT NOT NULL,
    address   TEXT NOT NULL DEFAULT '',
    phone     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_hd_stops ON hd_stops(hd_id, seq);

CREATE TABLE IF NOT EXISTS hd_changes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    hd_id        INTEGER NOT NULL REFERENCES hd_plans(id),
    called_at    TEXT NOT NULL,      -- when the resident called the RRC
    reason       TEXT NOT NULL,
    before       TEXT NOT NULL,      -- JSON: times, transport and stops before the change
    after        TEXT NOT NULL,
    approved_by  TEXT NOT NULL,
    recorded_at  TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS hd_changes_no_update BEFORE UPDATE ON hd_changes
    BEGIN SELECT RAISE(ABORT, 'Approved changes are append-only.'); END;
CREATE TRIGGER IF NOT EXISTS hd_changes_no_delete BEFORE DELETE ON hd_changes
    BEGIN SELECT RAISE(ABORT, 'Approved changes are append-only.'); END;

-- Resident Daily Travel Log: where the resident actually was, entry by entry. Never edited or
-- deleted; a wrong entry is voided with a reason (only the void columns can be set, once).
CREATE TABLE IF NOT EXISTS travel_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL REFERENCES employees(id),
    location_id   INTEGER REFERENCES locations(id),
    log_date      TEXT NOT NULL,      -- the sheet's date
    entry_at      TEXT NOT NULL,      -- date and time of the entry
    place         TEXT NOT NULL,
    address       TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    note          TEXT NOT NULL DEFAULT '',
    by_name       TEXT NOT NULL,
    recorded_at   TEXT NOT NULL,
    voided_at     TEXT,
    voided_by     TEXT,
    void_reason   TEXT
);
CREATE INDEX IF NOT EXISTS idx_travel_log ON travel_log(employee_id, log_date);
CREATE TRIGGER IF NOT EXISTS travel_log_no_delete BEFORE DELETE ON travel_log
    BEGIN SELECT RAISE(ABORT, 'Travel log entries are voided, never deleted.'); END;
CREATE TRIGGER IF NOT EXISTS travel_log_only_void BEFORE UPDATE ON travel_log
    WHEN OLD.voided_at IS NOT NULL OR NEW.voided_at IS NULL
      OR NEW.employee_id IS NOT OLD.employee_id OR NEW.location_id IS NOT OLD.location_id
      OR NEW.log_date IS NOT OLD.log_date OR NEW.entry_at IS NOT OLD.entry_at OR NEW.place IS NOT OLD.place
      OR NEW.address IS NOT OLD.address OR NEW.phone IS NOT OLD.phone OR NEW.note IS NOT OLD.note
      OR NEW.by_name IS NOT OLD.by_name OR NEW.recorded_at IS NOT OLD.recorded_at
    BEGIN SELECT RAISE(ABORT, 'Travel log entries can only be voided, once.'); END;

-- One row per resident departure (their Offsite punch). Opened automatically, closed
-- when they scan Onsite again. eta is NULL when no approved movement plan matched.
CREATE TABLE IF NOT EXISTS eta_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    out_punch_id  INTEGER NOT NULL UNIQUE REFERENCES punches(id) ON DELETE CASCADE,
    left_at       TEXT NOT NULL,
    plan_id       INTEGER REFERENCES movement_plans(id) ON DELETE SET NULL,
    original_eta  TEXT,
    eta           TEXT,
    verified      INTEGER NOT NULL DEFAULT 0,
    verified_by   TEXT,
    verified_at   TEXT,
    returned_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_eta_open ON eta_log(returned_at, eta);

CREATE TABLE IF NOT EXISTS eta_extensions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    eta_id      INTEGER NOT NULL REFERENCES eta_log(id) ON DELETE CASCADE,
    old_eta     TEXT,
    new_eta     TEXT NOT NULL,
    reason      TEXT NOT NULL,
    by_name     TEXT NOT NULL,
    at          TEXT NOT NULL
);

-- Log Book: entries written by staff. Never edited or deleted; the admin can void one
-- with a reason and it stays on record.
CREATE TABLE IF NOT EXISTS logbook (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,              -- when it happened
    kind         TEXT NOT NULL,              -- 'onsite' or 'offsite'
    category     TEXT NOT NULL,              -- activity type, or verification method
    employee_id  INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    contact      TEXT NOT NULL DEFAULT '',
    details      TEXT NOT NULL,
    result       TEXT,                       -- offsite only: VERIFIED / UNVERIFIED / NULL
    result_by    TEXT,
    result_at    TEXT,
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    voided_by    TEXT,
    voided_at    TEXT,
    void_reason  TEXT
);
CREATE INDEX IF NOT EXISTS idx_logbook_ts ON logbook(ts);

-- Home Detention: resident call-ins and security monitor check-ins, with location verification.
CREATE TABLE IF NOT EXISTS hd_calls (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL CHECK (kind IN ('call_in', 'check_in')),
    employee_id     INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    ts              TEXT NOT NULL,              -- when the call / check happened
    method          TEXT NOT NULL,              -- how the location was verified / how they checked
    phone           TEXT NOT NULL DEFAULT '',
    location        TEXT NOT NULL DEFAULT '',   -- where the resident said / was found to be
    location_result TEXT,                       -- VERIFIED / UNVERIFIED
    contact_result  TEXT,                       -- check-ins only: REACHED / NO_CONTACT
    note            TEXT NOT NULL DEFAULT '',
    created_by      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    location_id     INTEGER REFERENCES locations(id),
    voided_by       TEXT,
    voided_at       TEXT,
    void_reason     TEXT
);
CREATE INDEX IF NOT EXISTS idx_hd_calls_emp_ts ON hd_calls(employee_id, ts);
CREATE INDEX IF NOT EXISTS idx_hd_calls_ts ON hd_calls(ts);

-- Incident reports, filed from the Log Book. The original report is never edited;
-- later information goes in addenda, and reviewers set the status.
CREATE TABLE IF NOT EXISTS incidents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at      TEXT NOT NULL,
    location         TEXT NOT NULL,
    type             TEXT NOT NULL,
    severity         TEXT NOT NULL,
    description      TEXT NOT NULL,
    actions_taken    TEXT NOT NULL DEFAULT '',
    witnesses        TEXT NOT NULL DEFAULT '',
    injuries         INTEGER NOT NULL DEFAULT 0,
    injury_details   TEXT NOT NULL DEFAULT '',
    police           INTEGER NOT NULL DEFAULT 0,
    medical          INTEGER NOT NULL DEFAULT 0,
    notified         TEXT NOT NULL DEFAULT '',   -- '|'-separated
    follow_up        INTEGER NOT NULL DEFAULT 0,
    follow_up_details TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'OPEN',
    reported_by      TEXT NOT NULL,
    reported_at      TEXT NOT NULL,
    reviewed_by      TEXT,
    reviewed_at      TEXT,
    review_notes     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_incidents_at ON incidents(occurred_at);

CREATE TABLE IF NOT EXISTS incident_people (
    incident_id  INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    PRIMARY KEY (incident_id, employee_id)
);

CREATE TABLE IF NOT EXISTS incident_addenda (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id  INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    text         TEXT NOT NULL,
    by_name      TEXT NOT NULL,
    at           TEXT NOT NULL
);

-- Admin accounts: one per person, so every admin action is attributable.
CREATE TABLE IF NOT EXISTS admins (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT NOT NULL,
    name                TEXT NOT NULL,
    password_hash       TEXT NOT NULL,
    active              INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    failed_attempts     INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    last_login_at       TEXT,
    password_changed_at TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_admins_username ON admins(username COLLATE NOCASE);

-- Audit trail. Append-only: triggers below refuse UPDATE and DELETE, and each row carries
-- a SHA-256 hash of its contents chained to the previous row, so any edit is detectable.
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    actor_type  TEXT NOT NULL,              -- admin / staff / kiosk / system / anonymous
    actor_id    INTEGER,
    actor_name  TEXT NOT NULL,
    action      TEXT NOT NULL,
    entity      TEXT NOT NULL DEFAULT '',
    entity_id   TEXT NOT NULL DEFAULT '',
    site_id     INTEGER,
    details     TEXT NOT NULL DEFAULT '',
    ip          TEXT NOT NULL DEFAULT '',
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'The audit log is append-only.'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'The audit log is append-only.'); END;

-- Headcounts. Each row is one completed count of a site's In House Residents; it is never
-- edited. count_entries holds what staff marked for each resident and what the scans said.
CREATE TABLE IF NOT EXISTS counts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    location_id   INTEGER NOT NULL REFERENCES locations(id),
    kind          TEXT NOT NULL,              -- 'scheduled' or 'unscheduled'
    scheduled_for TEXT,                       -- the scheduled slot it covers, YYYY-MM-DDTHH:MM:00
    started_at    TEXT NOT NULL,
    completed_at  TEXT NOT NULL,
    by_name       TEXT NOT NULL,
    total         INTEGER NOT NULL,
    present       INTEGER NOT NULL,
    out_ok        INTEGER NOT NULL,
    unaccounted   INTEGER NOT NULL,
    notes         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_counts_site ON counts(location_id, completed_at);

CREATE TABLE IF NOT EXISTS count_entries (
    count_id      INTEGER NOT NULL REFERENCES counts(id),
    employee_id   INTEGER NOT NULL REFERENCES employees(id),
    status        TEXT NOT NULL,              -- PRESENT / OUT / UNACCOUNTED
    system_status TEXT NOT NULL,              -- from the scans: onsite / offsite / other_site / none
    note          TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (count_id, employee_id)
);

-- Unaccounted resident cases (possible escape / absconder). Opened from a count, the ETA
-- Log or by hand; each has a linked incident report. Steps are append-only.
CREATE TABLE IF NOT EXISTS unaccounted (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id        INTEGER NOT NULL REFERENCES employees(id),
    location_id        INTEGER NOT NULL REFERENCES locations(id),
    source             TEXT NOT NULL,         -- count / eta / manual
    count_id           INTEGER REFERENCES counts(id),
    eta_id             INTEGER REFERENCES eta_log(id),
    incident_id        INTEGER REFERENCES incidents(id),
    last_seen_at       TEXT,
    last_seen          TEXT NOT NULL DEFAULT '',
    discovered_at      TEXT NOT NULL,
    opened_by          TEXT NOT NULL,
    opened_at          TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'OPEN',   -- OPEN / ESCAPE / CLOSED
    escape_declared_at TEXT,
    escape_declared_by TEXT,
    outcome            TEXT,
    outcome_notes      TEXT NOT NULL DEFAULT '',
    closed_at          TEXT,
    closed_by          TEXT
);
CREATE INDEX IF NOT EXISTS idx_unaccounted_status ON unaccounted(status, location_id);

CREATE TABLE IF NOT EXISTS unaccounted_steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     INTEGER NOT NULL REFERENCES unaccounted(id),
    step        TEXT NOT NULL,
    done_at     TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    by_name     TEXT NOT NULL,
    at          TEXT NOT NULL
);

-- Resident medication list. Rows are never deleted (a medication is discontinued with a
-- reason); every add, change and discontinue writes a full snapshot to medication_history,
-- which is append-only.
CREATE TABLE IF NOT EXISTS medications (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id        INTEGER NOT NULL REFERENCES employees(id),
    name               TEXT NOT NULL,
    strength           TEXT NOT NULL DEFAULT '',
    dose               TEXT NOT NULL,
    route              TEXT NOT NULL,
    frequency          TEXT NOT NULL,
    times              TEXT NOT NULL DEFAULT '',      -- e.g. "08:00, 20:00"
    reason             TEXT NOT NULL DEFAULT '',      -- what it's for
    prescriber         TEXT NOT NULL DEFAULT '',
    pharmacy           TEXT NOT NULL DEFAULT '',
    rx_number          TEXT NOT NULL DEFAULT '',
    start_date         TEXT NOT NULL,
    end_date           TEXT NOT NULL DEFAULT '',
    controlled         INTEGER NOT NULL DEFAULT 0,
    storage            TEXT NOT NULL DEFAULT 'staff', -- 'staff' (held by staff) or 'self' (resident keeps it)
    instructions       TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'ACTIVE', -- ACTIVE / DISCONTINUED
    discontinued_at    TEXT,
    discontinued_by    TEXT,
    discontinue_reason TEXT NOT NULL DEFAULT '',
    version            INTEGER NOT NULL DEFAULT 1,
    created_by         TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    updated_by         TEXT,
    updated_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_medications_emp ON medications(employee_id, status);
CREATE TRIGGER IF NOT EXISTS medications_no_delete BEFORE DELETE ON medications
    BEGIN SELECT RAISE(ABORT, 'Medications are discontinued, never deleted.'); END;

-- Allergies and medication notes per resident (also versioned in medication_history).
CREATE TABLE IF NOT EXISTS medication_profiles (
    employee_id  INTEGER PRIMARY KEY REFERENCES employees(id),
    allergies    TEXT NOT NULL DEFAULT '',
    notes        TEXT NOT NULL DEFAULT '',
    updated_by   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS medication_profiles_no_delete BEFORE DELETE ON medication_profiles
    BEGIN SELECT RAISE(ABORT, 'Medication records are never deleted.'); END;

CREATE TABLE IF NOT EXISTS medication_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id    INTEGER NOT NULL REFERENCES employees(id),
    medication_id  INTEGER REFERENCES medications(id),   -- NULL for allergy / notes changes
    version        INTEGER NOT NULL,
    action         TEXT NOT NULL,     -- added / changed / discontinued / profile
    changes        TEXT NOT NULL,     -- JSON {field: [before, after]}
    snapshot       TEXT NOT NULL,     -- JSON of the whole record after the change
    reason         TEXT NOT NULL,
    by_name        TEXT NOT NULL,
    at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_med_history ON medication_history(employee_id, at);
CREATE TRIGGER IF NOT EXISTS medication_history_no_update BEFORE UPDATE ON medication_history
    BEGIN SELECT RAISE(ABORT, 'Medication history is append-only.'); END;
CREATE TRIGGER IF NOT EXISTS medication_history_no_delete BEFORE DELETE ON medication_history
    BEGIN SELECT RAISE(ABORT, 'Medication history is append-only.'); END;

-- Medication administration record (MAR): one row per dose given, refused, held or not
-- available. Never edited or deleted: a wrong entry is voided with a reason (only the void
-- columns can be set, once) and recorded again.
CREATE TABLE IF NOT EXISTS med_admin (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    medication_id  INTEGER NOT NULL REFERENCES medications(id),
    employee_id    INTEGER NOT NULL REFERENCES employees(id),
    location_id    INTEGER REFERENCES locations(id),
    scheduled_for  TEXT,                -- the scheduled dose time, NULL for an as-needed (PRN) dose
    given_at       TEXT NOT NULL,       -- when it was given / refused
    status         TEXT NOT NULL,       -- TAKEN / REFUSED / HELD / UNAVAILABLE
    dose           TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    by_name        TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    voided_at      TEXT,
    voided_by      TEXT,
    void_reason    TEXT
);
CREATE INDEX IF NOT EXISTS idx_med_admin_med ON med_admin(medication_id, given_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_med_admin_slot ON med_admin(medication_id, scheduled_for)
    WHERE voided_at IS NULL AND scheduled_for IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS med_admin_no_delete BEFORE DELETE ON med_admin
    BEGIN SELECT RAISE(ABORT, 'Administration records are voided, never deleted.'); END;
CREATE TRIGGER IF NOT EXISTS med_admin_only_void BEFORE UPDATE ON med_admin
    WHEN OLD.voided_at IS NOT NULL OR NEW.voided_at IS NULL
      OR NEW.medication_id IS NOT OLD.medication_id OR NEW.employee_id IS NOT OLD.employee_id
      OR NEW.location_id IS NOT OLD.location_id OR NEW.scheduled_for IS NOT OLD.scheduled_for
      OR NEW.given_at IS NOT OLD.given_at OR NEW.status IS NOT OLD.status OR NEW.dose IS NOT OLD.dose
      OR NEW.note IS NOT OLD.note OR NEW.by_name IS NOT OLD.by_name OR NEW.recorded_at IS NOT OLD.recorded_at
    BEGIN SELECT RAISE(ABORT, 'Administration records can only be voided, once.'); END;

-- Controlled substance counts: quantity on hand, counted by two people. Append-only.
CREATE TABLE IF NOT EXISTS med_counts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    medication_id  INTEGER NOT NULL REFERENCES medications(id),
    employee_id    INTEGER NOT NULL REFERENCES employees(id),
    location_id    INTEGER REFERENCES locations(id),
    counted_at     TEXT NOT NULL,
    received       REAL NOT NULL DEFAULT 0,   -- added since the last count (new fill)
    expected       REAL,                      -- NULL when it can't be worked out
    counted        REAL NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    by_name        TEXT NOT NULL,
    witness        TEXT NOT NULL,
    recorded_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_med_counts_med ON med_counts(medication_id, counted_at);
CREATE TRIGGER IF NOT EXISTS med_counts_no_update BEFORE UPDATE ON med_counts
    BEGIN SELECT RAISE(ABORT, 'Controlled substance counts are append-only.'); END;
CREATE TRIGGER IF NOT EXISTS med_counts_no_delete BEFORE DELETE ON med_counts
    BEGIN SELECT RAISE(ABORT, 'Controlled substance counts are append-only.'); END;

-- Home inspections and employment verifications. One record per residence or employer;
-- records are closed with a status, never deleted.
CREATE TABLE IF NOT EXISTS vf_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL REFERENCES employees(id),
    location_id   INTEGER REFERENCES locations(id),
    kind          TEXT NOT NULL,      -- home / employment
    status        TEXT NOT NULL DEFAULT 'PENDING',
    name          TEXT NOT NULL DEFAULT '',   -- employer name, or a label for the residence
    address       TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    contact       TEXT NOT NULL DEFAULT '',   -- sponsor / householder, or supervisor
    contact_role  TEXT NOT NULL DEFAULT '',   -- relationship, or job title
    occupants     TEXT NOT NULL DEFAULT '',
    purpose       TEXT NOT NULL DEFAULT '',
    position      TEXT NOT NULL DEFAULT '',
    schedule      TEXT NOT NULL DEFAULT '',
    pay           TEXT NOT NULL DEFAULT '',
    start_date    TEXT NOT NULL DEFAULT '',
    status_reason TEXT NOT NULL DEFAULT '',
    status_by     TEXT,
    status_at     TEXT,
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_by    TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_vf_records_emp ON vf_records(employee_id, kind);
CREATE TRIGGER IF NOT EXISTS vf_records_no_delete BEFORE DELETE ON vf_records
    BEGIN SELECT RAISE(ABORT, 'Verification records are closed, never deleted.'); END;

-- Notices given about a residence or job: to the sponsor / householder that the home may be
-- inspected at any time, or to the employer that the resident is in federal custody at the
-- facility and that employment will be verified. Append-only.
CREATE TABLE IF NOT EXISTS vf_notices (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id     INTEGER NOT NULL REFERENCES vf_records(id),
    given_to      TEXT NOT NULL,
    given_on      TEXT NOT NULL,      -- date
    method        TEXT NOT NULL,
    acknowledged  INTEGER NOT NULL DEFAULT 0,
    note          TEXT NOT NULL DEFAULT '',
    by_name       TEXT NOT NULL,
    recorded_at   TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS vf_notices_no_update BEFORE UPDATE ON vf_notices
    BEGIN SELECT RAISE(ABORT, 'Notices are append-only.'); END;
CREATE TRIGGER IF NOT EXISTS vf_notices_no_delete BEFORE DELETE ON vf_notices
    BEGIN SELECT RAISE(ABORT, 'Notices are append-only.'); END;

-- Each inspection visit or verification contact. Never edited or deleted: a wrong entry is
-- voided with a reason (only the void columns can be set, once).
CREATE TABLE IF NOT EXISTS vf_checks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id     INTEGER NOT NULL REFERENCES vf_records(id),
    checked_at    TEXT NOT NULL,
    method        TEXT NOT NULL,
    contact_name  TEXT NOT NULL DEFAULT '',
    result        TEXT NOT NULL,      -- VERIFIED / DISCREPANCY / UNABLE
    checklist     TEXT NOT NULL DEFAULT '{}',   -- JSON {item key: YES / NO / NA}
    note          TEXT NOT NULL DEFAULT '',
    by_name       TEXT NOT NULL,
    recorded_at   TEXT NOT NULL,
    voided_at     TEXT,
    voided_by     TEXT,
    void_reason   TEXT
);
CREATE INDEX IF NOT EXISTS idx_vf_checks_rec ON vf_checks(record_id, checked_at);
CREATE TRIGGER IF NOT EXISTS vf_checks_no_delete BEFORE DELETE ON vf_checks
    BEGIN SELECT RAISE(ABORT, 'Verifications are voided, never deleted.'); END;
CREATE TRIGGER IF NOT EXISTS vf_checks_only_void BEFORE UPDATE ON vf_checks
    WHEN OLD.voided_at IS NOT NULL OR NEW.voided_at IS NULL
      OR NEW.record_id IS NOT OLD.record_id OR NEW.checked_at IS NOT OLD.checked_at
      OR NEW.method IS NOT OLD.method OR NEW.contact_name IS NOT OLD.contact_name
      OR NEW.result IS NOT OLD.result OR NEW.checklist IS NOT OLD.checklist OR NEW.note IS NOT OLD.note
      OR NEW.by_name IS NOT OLD.by_name OR NEW.recorded_at IS NOT OLD.recorded_at
    BEGIN SELECT RAISE(ABORT, 'Verifications can only be voided, once.'); END;

CREATE TABLE IF NOT EXISTS unknown_scans (
    tag_uid     TEXT PRIMARY KEY,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    count       INTEGER NOT NULL DEFAULT 1
);
"""


def now():
    """Current local time, second precision, as a naive datetime."""
    return datetime.now().replace(microsecond=0)


def fmt(dt):
    """Store timestamps as sortable local ISO strings: 2026-11-27T08:01:05."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?)?$")


def csv_value(v):
    """A value as people read it in a CSV export: dates as 12/31/2026 and times as 12/31/2026 08:30
    (24-hour). A leading = + - @ gets a ' so a spreadsheet doesn't run it as a formula."""
    if isinstance(v, str):
        m = _ISO.match(v)
        if m:
            return f"{m[2]}/{m[3]}/{m[1]}" + (f" {m[4]}:{m[5]}" if m[4] else "")
        if v[:1] in ("=", "+", "-", "@"):
            return "'" + v
    return "" if v is None else v


class ReadableCSV:
    """csv.writer that writes every value with csv_value()."""
    def __init__(self, buf):
        self._w = csv.writer(buf)

    def writerow(self, row):
        self._w.writerow([csv_value(v) for v in row])


def parse(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.create_function("audit_hash", -1, audit_hash, deterministic=True)
    return g.db


AUDIT_FIELDS = ("at", "actor_type", "actor_id", "actor_name", "action", "entity", "entity_id",
                "site_id", "details", "ip")


def audit_hash(prev_hash, *fields):
    """SHA-256 over the previous row's hash and this row's fields."""
    text = "\x1f".join("" if v is None else str(v) for v in (prev_hash, *fields))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(app):
    with app.app_context():
        db = get_db()
        db.executescript(SCHEMA)
        # Databases created before categories existed: add the column.
        cols = {r["name"] for r in db.execute("PRAGMA table_info(employees)")}
        if "category" not in cols:
            db.execute("ALTER TABLE employees ADD COLUMN category TEXT NOT NULL "
                       f"DEFAULT '{DEFAULT_CATEGORY}'")
        # Staff Log logins (only set for staff categories).
        if "username" not in cols:
            db.execute("ALTER TABLE employees ADD COLUMN username TEXT")
        if "password_hash" not in cols:
            db.execute("ALTER TABLE employees ADD COLUMN password_hash TEXT")
        # BA/UA results on resident scans: NULL (not tested), 'POS' or 'NEG'.
        pcols = {r["name"] for r in db.execute("PRAGMA table_info(punches)")}
        for col in ("ba_result", "ua_result", "tests_by", "tests_at"):
            if col not in pcols:
                db.execute(f"ALTER TABLE punches ADD COLUMN {col} TEXT")
        # Log Book entries can link to an incident report.
        lcols = {r["name"] for r in db.execute("PRAGMA table_info(logbook)")}
        if "incident_id" not in lcols:
            db.execute("ALTER TABLE logbook ADD COLUMN incident_id INTEGER REFERENCES incidents(id)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_employees_username "
                   "ON employees(username COLLATE NOCASE)")
        _migrate_sites(db)
        _migrate_security(db)
        for old, new in MERGED_CATEGORIES.items():
            db.execute("UPDATE employees SET category = ? WHERE category = ?", (new, old))
        # Headcount schedule per site: comma-separated HH:MM; blank uses COUNT_TIMES.
        if "count_times" not in {r["name"] for r in db.execute("PRAGMA table_info(locations)")}:
            db.execute("ALTER TABLE locations ADD COLUMN count_times TEXT NOT NULL DEFAULT ''")
        _migrate_reg_numbers(db)
        _migrate_resident_details(db)
        _install_live_triggers(db)
        db.commit()
    app.teardown_appcontext(close_db)


# Live updates: open pages poll a change counter (see /api/changes and app.js) and redraw
# themselves when it moves. Triggers bump the counter on every insert, update and delete, so
# any new or changed entry in any log is picked up without each feature having to remember.
#   logs  - every table except the ones below
#   audit - the audit log, which only the audit log page shows
LIVE_SKIP_TABLES = {"live_changes", "admins"}
# Sign-in bookkeeping on people's records isn't something any page shows.
LIVE_SKIP_COLUMNS = {"employees": {"failed_attempts", "locked_until", "last_login_at", "password_hash",
                                   "password_changed_at", "must_change_password"}}


def _install_live_triggers(db):
    db.execute("CREATE TABLE IF NOT EXISTS live_changes (name TEXT PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT OR IGNORE INTO live_changes (name) VALUES ('logs'), ('audit')")
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                       "AND name NOT LIKE 'sqlite_%'")]
    # Recreated on every start so tables and columns added by later versions are covered too.
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'live\\_%' "
                              "ESCAPE '\\'").fetchall():
        db.execute(f'DROP TRIGGER "{name}"')
    for table in tables:
        if table in LIVE_SKIP_TABLES:
            continue
        key = "audit" if table == "audit_log" else "logs"
        bump = f"BEGIN UPDATE live_changes SET n = n + 1 WHERE name = '{key}'; END"
        cols = ""
        if table in LIVE_SKIP_COLUMNS:
            keep = [r["name"] for r in db.execute(f'PRAGMA table_info("{table}")')
                    if r["name"] not in LIVE_SKIP_COLUMNS[table]]
            cols = " OF " + ", ".join(f'"{c}"' for c in keep)
        db.execute(f'CREATE TRIGGER "live_{table}_ins" AFTER INSERT ON "{table}" {bump}')
        db.execute(f'CREATE TRIGGER "live_{table}_upd" AFTER UPDATE{cols} ON "{table}" {bump}')
        db.execute(f'CREATE TRIGGER "live_{table}_del" AFTER DELETE ON "{table}" {bump}')


def live_version(db=None):
    """The change counters, e.g. {"logs": 812, "audit": 95}."""
    db = db or get_db()
    return {r["name"]: r["n"] for r in db.execute("SELECT name, n FROM live_changes")}


DEFAULT_SITE = ("Main Site", "main")


def _migrate_sites(db):
    """Multi-site support. Existing data moves to a default site so nothing is lost."""
    if db.execute("SELECT COUNT(*) FROM locations").fetchone()[0] == 0:
        db.execute("INSERT INTO locations (name, code, created_at) VALUES (?, ?, ?)",
                   (*DEFAULT_SITE, fmt(now())))
    for table, col in (("employees", "location_id"), ("punches", "location_id"), ("logbook", "location_id"),
                       ("incidents", "location_id"), ("unknown_scans", "location_id")):
        cols = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} INTEGER REFERENCES locations(id)")
    first = "(SELECT MIN(id) FROM locations)"
    db.execute(f"UPDATE employees SET location_id = {first} WHERE location_id IS NULL")
    # A scan's site is where it was made; older scans were made at the person's own site.
    db.execute("""UPDATE punches SET location_id = (SELECT location_id FROM employees e
                  WHERE e.id = punches.employee_id) WHERE location_id IS NULL""")
    for table, who in (("logbook", "employee_id"), ("incidents", None)):
        if who:
            db.execute(f"""UPDATE {table} SET location_id = (SELECT location_id FROM employees e
                           WHERE e.id = {table}.{who}) WHERE location_id IS NULL""")
        db.execute(f"UPDATE {table} SET location_id = {first} WHERE location_id IS NULL")
    db.execute(f"UPDATE unknown_scans SET location_id = {first} WHERE location_id IS NULL")
    db.executescript(f"""
        CREATE INDEX IF NOT EXISTS idx_employees_site ON employees(location_id);
        CREATE INDEX IF NOT EXISTS idx_punches_site ON punches(location_id, ts);
        -- Anything added without a site gets a sensible one.
        CREATE TRIGGER IF NOT EXISTS employees_default_site AFTER INSERT ON employees
            WHEN NEW.location_id IS NULL
            BEGIN UPDATE employees SET location_id = {first} WHERE id = NEW.id; END;
        CREATE TRIGGER IF NOT EXISTS punches_default_site AFTER INSERT ON punches
            WHEN NEW.location_id IS NULL
            BEGIN UPDATE punches SET location_id = (SELECT location_id FROM employees
                  WHERE id = NEW.employee_id) WHERE id = NEW.id; END;
    """)


def _migrate_security(db):
    """Columns for lockout, forced password changes and voiding instead of deleting."""
    adds = {
        "employees": ("failed_attempts INTEGER NOT NULL DEFAULT 0", "locked_until TEXT",
                      "must_change_password INTEGER NOT NULL DEFAULT 0", "password_changed_at TEXT",
                      "last_login_at TEXT"),
        # ua_by_key: who recorded the UA result ("staff:4"); a different person verifies it.
        "punches": ("created_by TEXT", "voided_at TEXT", "voided_by TEXT", "void_reason TEXT",
                    "ua_by_key TEXT", "ua_verified_by TEXT", "ua_verified_key TEXT", "ua_verified_at TEXT",
                    "ua_verified_how TEXT"),
        # searched_by: the staff who did a vehicle search; contraband_stored: where found contraband was put.
        "secondary_log": ("voided_at TEXT", "voided_by TEXT", "void_reason TEXT", "searched_by TEXT",
                          "contraband_stored TEXT", "contraband_by TEXT", "contraband_at TEXT"),
    }
    for table, cols in adds.items():
        have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col.split()[0] not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")


def normalize_reg(raw):
    """A federal register number as NNNNN-NNN, or None if it isn't one. Accepts 12345678,
    12345-678 or 12345 678."""
    import re
    m = re.fullmatch(r"(\d{5})[-\s]?(\d{3})", str(raw or "").strip())
    return f"{m.group(1)}-{m.group(2)}" if m else None


def check_reg(raw, emp_id=None):
    """(register number, error). Blank gives (None, None)."""
    if not str(raw or "").strip():
        return None, None
    reg = normalize_reg(raw)
    if reg is None:
        return None, f"“{str(raw).strip()[:20]}” isn't a register number. Use 5 digits, a dash, then 3 digits, e.g. 12345-678."
    other = get_db().execute("SELECT name FROM employees WHERE reg_no = ? AND id IS NOT ?", (reg, emp_id)).fetchone()
    if other:
        return None, f"Register number {reg} already belongs to {other['name']}."
    return reg, None


def _migrate_reg_numbers(db):
    """Register numbers on the resident's own record. Residents without one get the number
    from their latest religious service or movement plan request, when it's valid and no one
    else has it."""
    if "reg_no" not in {r["name"] for r in db.execute("PRAGMA table_info(employees)")}:
        db.execute("ALTER TABLE employees ADD COLUMN reg_no TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_employees_reg ON employees(reg_no) WHERE reg_no IS NOT NULL")
    marks = ",".join("?" * len(RESIDENT_CATEGORIES))
    rows = db.execute(
        f"""SELECT e.id, (SELECT reg_no FROM (SELECT reg_no, created_at FROM religious_requests WHERE employee_id = e.id
                          UNION ALL SELECT reg_no, created_at FROM itineraries WHERE employee_id = e.id)
                          ORDER BY created_at DESC LIMIT 1) AS reg
            FROM employees e WHERE e.reg_no IS NULL AND e.category IN ({marks})""", RESIDENT_CATEGORIES).fetchall()
    for r in rows:
        reg = normalize_reg(r["reg"])
        if reg and not db.execute("SELECT 1 FROM employees WHERE reg_no = ?", (reg,)).fetchone():
            db.execute("UPDATE employees SET reg_no = ? WHERE id = ?", (reg, r["id"]))


def _migrate_resident_details(db):
    """Columns for a resident's physical description. Height is in inches, weight in pounds."""
    have = {r["name"] for r in db.execute("PRAGMA table_info(employees)")}
    for col in ("dob TEXT", "sex TEXT", "height_in INTEGER", "weight_lb INTEGER", "eye_color TEXT",
                "hair_color TEXT", "marks TEXT"):
        if col.split()[0] not in have:
            db.execute(f"ALTER TABLE employees ADD COLUMN {col}")


def age_on(dob, today):
    """Whole years old on `today` (a date), or None when the date of birth isn't known."""
    if not dob:
        return None
    born = datetime.strptime(dob, "%Y-%m-%d").date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def height_text(inches):
    return f"{inches // 12}′ {inches % 12}″" if inches else ""


def normalize_uid(raw):
    """Readers differ in formatting; compare tags as upper-case with no separators."""
    if raw is None:
        return ""
    return "".join(ch for ch in str(raw).strip().upper() if ch.isalnum())
