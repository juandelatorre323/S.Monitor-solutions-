# S.Monitor Solutions RFID Time Clock

A small web app that records when people go onsite and offsite, using RFID tags.

An employee taps their badge once to go **onsite** and again to go **offsite**. Every scan is saved with a timestamp, and the admin pages show who is onsite and the full scan log. Hours can be exported to CSV.

## Features

- **Finding your way around:** the menu groups pages by purpose, the start pages have a button for each everyday job, and **How Do I…?** (`/help`) gives short steps and explains the terms. Everyone sees only what their role can open. The wording is all in `timeclock/menu.py`.
- **Kiosk page** (`/`): a large clock with a scan prompt. Each scan shows a coloured confirmation (welcome / goodbye with the time) and a beep. A side panel lists who is onsite right now.
- **Onsite and offsite:** each scan flips the person between Onsite and Offsite, so they don't need to pick a button.
- **Double-tap protection:** a second scan of the same tag within 10 seconds is ignored (you can change this).
- **Unknown tags** are logged, appear on the dashboard and can be registered in one click.
- **Multiple sites** (`/admin/locations`, **Sites** in the admin menu): several facilities can share one installation.
  - **Sites list:** each site has a name, an address, a phone number and a short **kiosk code**. Existing data is moved to a default *Main Site* the first time the app starts with this version. Rename it on the Sites page.
  - **Everyone belongs to one site:** pick the site when adding someone, and change it under Employees (or Residents) → Edit. Their scans, BA/UA results, Secondary Log entries, movement plans and ETA Log entries go with them.
  - **Log Book entries and incident reports** are recorded at the site of the person who wrote them.
  - **Staff see only their own site:** Administrative / Case Managers and Security Monitors see only their site's people and records on every page. Opening another site's record by its link shows "not found".
  - **The admin sees every site.** A site switcher in the top bar narrows every page (dashboard, employees, logs, exports and so on) to one site. With *All sites* selected, the dashboard shows a per-site summary (onsite now, active people, residents overdue, kiosk link), and new Log Book entries and incident reports ask which site they're for.
  - **One kiosk link per site:** for example `/kiosk/downtown`. Open it on that site's kiosk and bookmark it. Each scan records the site it was made at, so a staff member visiting another site shows in that site's *Onsite now* list, and in exports as *scanned_at_site*. The overdue alert on a kiosk lists that site's residents only. With one active site, `/` is its kiosk. With several, `/` asks which site the kiosk is at.
  - **Transferring someone to another site:** on their Edit page, use **Transfer To Another Site** and give a reason. From then on they belong to the new site. Their past scans and log entries stay with the site where they happened. Each transfer is listed under **Site History** and in the audit log of both sites. A person's site can only be changed this way, so every move is on record.
  - **Approved kiosks only:** badge scans are only accepted from devices an admin has approved, so residents can't sign in or out from their own phones. On the kiosk itself, sign in as an admin, open **Sites → Kiosks**, name the kiosk, pick its site and click **Approve This Device**; then log out. The limit turns on with the first approval, and the dashboard shows a warning until then. Approval is tied to that browser and web address: clearing its cookies, or switching browser or address, means approving again. Remove a lost or retired kiosk on the same page. Approvals and removals are in the audit log.
  - **Names are hidden elsewhere:** the kiosk page's *Onsite Now* list shows only on approved kiosks, or when staff or an admin are signed in. Everyone else sees no names.
  - **Adding a medication from a resident's Edit page:** residents' Edit pages have a **Medications** section with **Add Medication** (the same form, reason and history as on the Medications page) and a link to their full medication record.
  - **Movement plans on a resident's Edit page:** residents' Edit pages have a **Movement Plans** section listing their plans from the last two weeks onwards. Administrative / Case Managers and the admin can add a plan (**Add Movement Plan**) and edit any plan right there (**Edit** opens the plan's form below the list); saving comes back to the Edit page. Plans made from a religious services request, an itinerary or a home detention plan link to that request instead, since they're changed there. Other staff see the list read-only. The **Movement Plans** tab still lists everyone's plans.
  - **Editing in place:** on the Sites list, the Movement Plans list, a resident's Medications and a resident's Verifications, **Edit** (or **Change**) opens that item's form in a row right under it. Save and you're back on the same list, with your filters kept. A mistake on the Sites list shows the form again there; elsewhere the item's full page opens with the error and what you typed. New movement plans are added from **+ New Movement Plan** at the top of the list. Each item's own page (History, Open) still works for its history, notices and checks.
  - **Separate lists for staff and residents:** **Employees** lists Administrative / Case Managers and Security Monitors; **Residents** lists In House and Home Detention Residents, with their register numbers and the box for filling in missing ones. Each has its own add form, category filters and archived view, and adding or saving someone returns to the list they're on. An unknown badge on the dashboard can be added as staff or as a resident. Administrative staff see both lists for their site. Case Managers see the Residents list for their site and can edit residents from it, but only the admin and Administrative staff can add people.
  - **Editing people from the Employees and Residents lists:** **Edit** on a person's row opens their whole Edit page (details, photo, medications, movement plans, login, transfer, archive and delete) in the row under them, loaded the first time it's opened. **Save** returns to the list at their row; the other actions (a photo, a login, a medication or plan) come back with their editor still open. Filters are kept. **Open as a full page** at the bottom opens the usual Edit page. Administrative / Case Managers get this for residents.
  - **Administrative / Case Managers can add people:** Administrative / Case Managers get an **Employees** tab that lists their site's people and has the **Add Employee** form. They can add staff and residents in any category, always at their own site (there's no site picker for them). Giving a new staff member a Staff Log login stays with the admin. Staff badge numbers (Tag IDs) are shown only to the admin, because a badge number signs in at a kiosk. Each addition is in the audit log under their name.
  - **Staff can edit residents:** Administrative / Case Managers can open a resident's Edit page (the **Edit Resident** button on the resident's medication record) and change everything on it: details, badge, photo, medications, archive, transfer and delete. Only for residents at their own site, a resident can't be made staff, and logins stay with the admin. Every change is in the audit log under their name.
  - **Typing a badge number:** if a badge won't read, type its number in the **Type Badge Number** box on the kiosk and press Enter. The box only shows on devices that may scan, and it clears itself after 15 seconds.
  - **Back to the kiosk when left idle:** opening the kiosk marks that browser tab as a kiosk. If someone in that tab goes on to another page, such as Staff Sign In, Admin or the Staff Log, and walks away, the page goes back to the kiosk after 2 minutes with nobody touching it. A countdown shows for the last 15 seconds; a tap keeps the page open. Staying signed in is unchanged. Other tabs and computers aren't affected. Change the time with `KIOSK_IDLE_SECONDS` (0 turns it off).
  - **Deactivating or deleting a site:** unticking *Active* takes its kiosk offline. A site can only be deleted while nobody belongs to it and it has no records.
- **Register numbers (Reg. #)** for residents: each In House or Home Detention Resident's federal register number is kept on their record.
  - **Format:** 5 digits, a dash, then 3 digits (e.g. 12345-678). `12345678` and `12345 678` are accepted and tidied. No two people can have the same number, which a unique database index also enforces.
  - **Assigning missing numbers:** the Residents page lists every active resident without one, with a box next to each, so several can be filled in at once. Blank boxes are skipped. The dashboard shows how many residents still need one. A number can also be entered when a resident is added, or on their Edit page.
  - **Changes:** a number can be corrected but not removed, and only residents can have one. Every assignment and correction goes in the audit log with the old and new values.
- **Resident description and photo:** on a resident's record (**Employees** → the resident), the admin can fill in a physical description and add a photo.
  - **Description:** date of birth (their age is worked out from it), sex, height in feet and inches, weight in pounds, eye color, hair color, and scars, marks and tattoos. Every field is optional. Unlikely values (such as an age over 110 or a height over 7 feet) are refused.
  - **Photo:** a JPEG, PNG or WebP under 5 MB. On a phone or tablet you can take one with the camera. The app checks the file really is an image.
  - **Where it shows:** the resident check-in page (so staff can confirm who scanned in), unaccounted and escape case pages, and the resident activity report.
  - **Privacy:** photos are stored beside the database (`instance/photos`), not in the public files, and only signed-in staff see residents at their own site. The browser isn't allowed to keep a copy.
  - **Changes:** replacing or removing a photo keeps the old file. Every description change and photo change goes in the audit log.
  - **Existing data:** the first time the app starts with this version, residents without a number get the one from their latest religious service or movement plan request, if it's valid and nobody else has it.
  - **Request forms:** religious service and movement plan requests fill in the resident's number. A number that doesn't match the resident's record is refused. If the resident has no number yet, the one entered on the form is saved to their record.
- **Name search:** every dropdown that lists people (residents, staff, employees) has a search box beside it. Type any part of a name to narrow the list; Enter picks the first match. Clearing the box shows everyone again.
- **Four employee categories:** Administrative / Case Managers, Security Monitors, In House Residents and Home Detention Residents. Each person gets one when they are added, and it can be changed later. The category shows as a coloured label on the kiosk and the admin pages. Employees, logs, hours and CSV exports can all be filtered by category, and the dashboard shows how many people from each category are onsite.
- **Staff Log** (`/staff`): one log of past Onsite/Offsite scans (read-only, apart from BA/UA results) and of vehicle searches, pat downs and bag checks (see **Searches** below), for **Administrative / Case Managers and Security Monitors**. Each staff member signs in with their own username and password. Residents can't have a login. Staff can filter by person, category, date and BA/UA results (any positive, BA positive or UA positive). It shows the last 7 days by default. They can't edit or delete anything or open the admin pages.
- **Breathalyzer (BA) and Urinalysis (UA) results:** every scan by an **In House Resident** or **Home Detention Resident** has BA and UA columns, each with a Positive and a Negative check box. They appear in both the admin Logs and the Staff Log.
  - Ticking one box unticks the other, and ticking neither means the test wasn't done.
  - Each tick saves straight away and records who set it and when.
  - Positive results are highlighted in red.
  - The admin and all staff (Administrative / Case Managers, Security Monitors) can record results. Apart from these results, the Staff Log stays read-only.
  - The scans CSV includes the BA and UA results, who recorded them and when.
  - **Second staff verifies every UA.** Once a UA result is recorded, it shows **Needs second staff** in red until a different staff member verifies it:
    - Either that person, signed in themselves, picks **Me**, or someone picks them from the list and they confirm with their own badge (approved kiosks only) or password.
    - The person who recorded the result can't verify it, and a wrong password counts toward that account's lockout.
    - The cell then shows who verified it and when. Changing the UA result clears the verification, so it needs verifying again.
    - Each verification is in the audit log, with how the verifier confirmed.
- **Home inspections and employment verifications** (`/verifications`): residences and employers per resident, the notices given to sponsors and employers, and every inspection and verification contact. See [below](#home-inspections-and-employment-verifications).
- **Searches** (in the **Staff Log**; the old `/secondary` address redirects there): **Vehicle Searches**, **Pat Downs** and **Bag Checks** for In House and Home Detention Residents. Official calls have their own **Call Log** (see Accountability).
  - **Each entry** has its own date and 24-hour time stamp, an optional note (for example the vehicle plate or who was called) and result check boxes.
  - **Several types at once:** tick one or more types when adding. Each ticked type is saved as its own entry with the same time and note, and its own result.
  - **Results:** each entry is *Clear* or *Contraband found*. Ticking one unticks the other.
  - **Searched By (vehicle searches):** a vehicle search must name the staff who searched the vehicle, which may be different from whoever logs it. Tick one or more of the site's staff; the person signed in is ticked by default. Their names show with the entry and in the CSV.
  - **Where contraband was put:** an entry with *Contraband found* must say where the contraband was put, e.g. "Evidence locker 2, bag #1145". If a result is changed to *Contraband found* later, the entry shows **Where was it put?** in red until someone fills it in. Each change records who and when, and goes in the audit log.
- **Call Log** (`/accountability/calls`, the *Call Log* tab under **Accountability**): one log of every call about a resident's whereabouts. Pick the type at the top of the form: **Official Call**, **Resident Call-In** or **Monitor Check-In** (call-ins are for Home Detention Residents and check-ins for every resident, both described under *Home Detention entries* below). Filter by type, resident, result or dates; the admin can export every type together as CSV.
  - **In House Call Log** (`/accountability/calls/in-house`, its own tab): the same log for In House Residents only, with official calls plus residents calling in and check-ins on them while they're out. Its entries also show in the main Call Log.
  - **Official calls:** calls about residents, such as whereabouts checks, employment verification or calls to a movement plan destination. Each call records the resident, the time, the number called, who staff spoke with, the purpose, a note and the result: *Verified* or *Not verified*. Every call needs a result; to correct one, tick the other box, which saves straight away. Calls are never edited or deleted; the admin can void one with a reason, and it stays on the log struck through. Filter by resident, result or dates; the admin can export it as CSV. Calls also appear in the Log Book timeline and in the daily and resident reports. Official calls logged in the Secondary Log before the Call Log existed were moved into it automatically, and each move is recorded in the audit log.
  - **Saving:** results can be set when the entry is added or ticked later, and each tick saves straight away.
  - **Highlighting:** *Contraband found* and *Not verified* are highlighted in red.
  - **Audit trail:** the log shows who logged each entry and who last set its result, each with a time stamp.
  - **Who can use it:** the admin and all staff can add entries and set results. Only the admin can delete entries or export the log to CSV.
  - **Customising:** to change the types or their result labels, edit `SECONDARY_TYPES` in `timeclock/db.py`.
- **Resident check-in** (`/checkin/<scan>`): when an In House or Home Detention Resident scans in, their BA/UA boxes and the Secondary Log form come up automatically.
  - **On the kiosk:** if a staff member or the admin is signed in on the kiosk, the check-in opens over it. Tick results and log entries there, then press **Done**. Scans keep working while it's open, and the bar at the top shows the latest one. An unattended kiosk opens nothing, so residents can't record their own results.
  - **On staff and admin pages:** a notice pops up in the corner (with a chime) for each resident who scanned in at your site. Click it to open their check-in. It goes away once a BA or UA result is recorded, when you dismiss it, or after `CHECKIN_ALERT_MINUTES` (default 30).
- **Home Detention entries** (in the **Call Log**): call-ins from Home Detention Residents and check-ins on any resident, with location checks. The Accountability page also lists any Home Detention Resident who needs attention. The old `/home-detention` and `/accountability/home-detention` addresses redirect to the Call Log.
  - **Resident call-ins:** when a resident calls in, log where they say they are and how you checked it: caller ID matches their approved phone, called back on the approved phone, GPS, video call or other. Then tick **Location verified** or **Location not verified**.
  - **Monitor check-ins:** a secondary log for security monitors who check on any In House or Home Detention Resident by phone call, visit, GPS or video call. Tick **Successful call** or **Unsuccessful call**, plus the location result. An unsuccessful call always counts as not verified. The log shows both boxes with the right one ticked.
  - **Last contact:** a table at the top of the Call Log lists each active resident's latest call-in and check-in. It flags anyone not reached in `HD_CONTACT_HOURS` (default 4), and anyone whose last call or check didn't verify their location. The *Log call-in* and *Check in* buttons fill in the form for that resident.
  - **Records:** entries can't be edited. The admin can void one with a reason, and it stays listed, struck through. Entries also appear in the Log Book timeline and the Audit Log.
- **Movement Plans** (`/movement`): a form for each In House or Home Detention Resident that says where they may go, when they leave and when they must be back.
  - **What's on the form:** date, 24-hour leave and return-by times, destination, address, purpose, transportation, contact phone, notes or conditions, and status (Pending, Approved, Denied or Cancelled).
  - **Residents overview:** lists every resident with their upcoming approved and pending plans, their next time out, and buttons to view or add plans.
  - **Who can change plans:** **Administrative / Case Managers** and the admin can add, edit and copy plans for any resident. *Copy* pre-fills a new form for the next day, which is handy for repeating schedules such as work shifts.
  - **Who can only view:** Security Monitors see the same pages read-only.
  - **Deleting:** plans are never deleted. A plan that won't happen is set to Cancelled.
  - **Audit trail:** each plan records who created it and who last edited it, with time stamps.
  - **Customising:** to change the purpose choices, edit `PURPOSES` in `timeclock/movement.py`.
  - **Plan requests (itineraries)** (`/movement/itineraries`, the *Plan requests* tab): the paper *Movement Plan – Request and Approval* form, kept online.
    - **The request:** resident, register number, date, mode of transportation, then the itinerary. The first row is leaving the facility and the last is arriving back. Each row uses the site's name, address and phone from the Sites page. In between are up to six stops, each with arrive and depart times, a purpose code (JS Job Search, W Work, S School, V Volunteering, CT Community Time, M Medical, P Programming), name and address, phone and comments. The times must run in order.
    - **Conditions statement:** the six conditions from the paper form are shown, and the resident's acknowledgement is recorded with who recorded it and when. A request can't be approved without it.
    - **Approval:** a Case Manager or the admin (Case Manager / APD / PD on the paper form) approves it, which records their name and the time. If an approved itinerary is changed, it goes back to Pending and needs the resident's acknowledgement and approval again.
    - **Returning after work:** an itinerary with community time after work is refused unless a Program Director exception is recorded with the director's name and the reason.
    - **Linked movement plan:** each request creates a movement plan (leave = departing the facility, return = arriving back), so the ETA Log tracks the trip. The plan is changed only through the request, and a request can't be changed after the trip is over.
    - **Call-ins:** any staff member records each call from the resident while they're out: where they are or are going, whether it's on the itinerary (a note is required if not), and who took the call. Call-ins can't be edited or deleted.
    - **Print form** prints the request in the paper form's layout. **Copy to another day** starts a new pending request with the same stops.
  - **Home detention plans** (`/movement/home-detention`, the *Home detention plans* tab): the paper *Home Detention Accountability Movement Plan*, for Home Detention Residents only.
    - **The plan:** name, Reg. #, date, every mode of transportation that applies, then the itinerary: leave home, up to 12 stops (arrival and departure times, location and address, telephone number), and back home. The home address comes from the resident's approved residence under Verifications, if there is one. The times must run in order.
    - **Approval before movement:** the resident's signature is recorded, then a Case Manager or the admin approves it. A plan can't be approved once its leave time has passed. Plans for today that aren't approved are listed at the top of the tab.
    - **Changes to an approved plan:** the resident must call the RRC for approval before the location change. Any staff member on duty records the time of the call, what changed and why, and the new itinerary; the plan stays approved. Stops already started and the leave time (once they've left) can't be changed, and a new or changed stop must start later than now. Each approved change is kept with the plan before and after, and can't be edited or deleted. A Case Manager or the admin can cancel an approved plan with a reason.
    - **Linked movement plan:** each plan creates a movement plan, which is changed only through the home detention plan. Nothing can be changed after the return time.
    - **Print form** prints it in the paper form's layout, with the transport modes circled. **Copy to another day** repeats a regular schedule.
  - **Daily travel log** (`/movement/travel`, the *Daily travel log* tab): the paper *Resident Daily Travel Log*. It records where the resident actually went, entry by entry.
    - **Each entry:** date and 24-hour time, location, address, telephone number and an optional note, with who recorded it. Any staff member can add entries. An entry can be dated the day after the log's date, for trips past midnight, but not in the future.
    - **Checked against the plan:** each entry is compared with the resident's approved movement plans that day, including itineraries, home detention plans and religious services. An entry whose time falls outside every approved leave-to-return window is flagged **Outside approved plan**. The check is by time only, not by place, so staff still compare the location with the plan.
    - **Corrections:** entries can't be edited or deleted, which a database trigger enforces. A wrong entry is voided with a reason and stays on the log, struck through.
    - **Overview and printing:** the tab lists every resident with entries that day and how many are outside the plan. **Print log** prints the day in the paper form's layout, with the resident's Reg. # and 16 lines.
  - **Religious services** (`/movement/religious`, the *Religious services* tab): the paper *Request to Attend Religious Services* form, kept online.
    - **The request:** resident and register number, name of church, phone, address, city/state/ZIP, mode of transportation (POV, T/P, Bus, Walk, Taxi, Bike, Uber/Lyft), with whom, date of service, time the service starts, depart RRC and return times, and whether the resident signed the request.
    - **Approval:** a Case Manager or the admin sets the status. Approving it records their name and the time, in place of the program manager's signature.
    - **Linked movement plan:** each request creates a movement plan with the purpose *Religious services*, so it shows in Movement Plans and the ETA Log uses its return time. The plan is changed only through the request.
    - **Verification on return:** any staff member records whether the resident brought back the service bulletin or program; *No bulletin* needs a note. Approved requests past their return time and not yet verified are listed under **Waiting for verification**. A verified request can't be changed, which a database trigger enforces.
    - **Print pass:** prints the request in the same layout as the paper form, with the transport mode circled and lines for the resident's signature and the program manager's approval.
    - **Copy to next week** starts a new pending request for the same church a week later.
- **ETA Log** (`/eta`): every resident who is offsite, and when they're expected back. It's for **Security Monitors**, **Administrative / Case Managers** and the admin.
  - **Opening:** an entry opens automatically when an In House or Home Detention Resident scans **Offsite**, whether by badge or by a manual punch. The ETA is the return-by time of their **approved movement plan** for that day. With no approved plan, the entry shows *No approved plan* and has no ETA.
  - **Offsite now:** lists **Overdue** residents first, highlighted red, then those with no ETA, then everyone else by soonest ETA. A live countdown shows "due in 25 min" or "40 min late", and the page refreshes every minute.
  - **Verified:** a check box that saves immediately and records who ticked it and when.
  - **Extend / Set ETA:** sets a new date and 24-hour time, and needs a reason. An extension must be later than the current ETA. Every extension is listed under the resident with who made it, when, and the old and new times.
  - **Follows the movement plan:** while the resident is out, the ETA stays matched to their plan's return-by time. A plan approved, edited, cancelled or denied after they left updates the entry the next time the log is viewed or checked, and each change is recorded in the Audit Log as *ETA matched to movement plan*. Once staff extend an ETA by hand, their time is kept. Entries for residents who are already back are not changed.
  - **Closing:** the entry closes when the resident scans **Onsite** again. The **Returned** list then shows whether they were on time or how many minutes late, with the original ETA if it was extended. It can be filtered by resident and date.
  - **Dashboard:** the admin dashboard shows a **residents overdue** count that links to the log.
  - **Kiosk overdue alert (Security Monitors and Administrative / Case Managers):** the public kiosk never shows resident names. Two ways a Security Monitor or Administrative / Case Manager sees overdue residents there:
    - **Badge scan:** when a Security Monitor or Administrative / Case Manager scans their own badge, the scan card lists every overdue resident and how late they are, for 15 seconds. It shows "No residents overdue" when everyone is on time.
    - **Signed in on the kiosk:** tap **Staff Sign In** at the bottom of the kiosk and sign in with a Security Monitor or Administrative / Case Manager login (the admin login also works). The kiosk then keeps a red **overdue banner** at the top. It refreshes every 30 seconds, sounds a tone when a new resident becomes overdue, and links to the ETA Log. The footer shows *Overdue Alerts On* while it's active.
- **Log Book** (`/logbook`): a time-stamped record of everything that happens on a shift. All staff and the admin can use it.
  - **Onsite activity:** headcount / wellness, incident, visitor, delivery, maintenance, shift change or general note. Each has details and, optionally, a resident and a person contacted.
  - **Offsite verification:** checks that a resident who is out is where they should be. It records the method (phone call to the resident, call to the employer or destination, site visit, GPS / electronic monitoring, other), who was contacted, details, and **Verified / Not verified** check boxes. A *Verified* result also ticks Verified on the resident's open ETA Log entry. *Not verified* is highlighted red.
  - **System events:** shown alongside entries by default, for a complete record: kiosk scans and manual punches, BA/UA results, Secondary Log entries, and ETA verifications and extensions. Untick *Include system events* to hide them.
  - **Filters:** by date range, entry type and resident. It shows today by default. **Print** gives a clean paper copy.
  - **Entries can't be edited or deleted.** The admin can **void** one with a reason. It stays in the book, struck through, marked VOID with who voided it, when and why.
  - **Customising:** to change the activity types or verification methods, edit `ONSITE_TYPES` and `VERIFY_METHODS` in `timeclock/logbook.py`.
  - **Incident reports** (`/logbook/incidents`): any staff member can file one from the Log Book with **+ Incident report**.
    - **What's on the form:** date and 24-hour time, location, type (altercation, contraband, substance use, medical emergency, injury, threat, property damage, rule violation, absconding, fire/safety, other), severity (Low, Medium, High, Critical), residents involved (several can be ticked), staff and witnesses, what happened and actions taken.
    - **Check boxes:** injuries (details required), medical/EMS, police called, who was notified, and follow-up needed (details required).
    - **Log Book entry:** filing adds an *Incident* entry to the Log Book, highlighted, that links to the full report.
    - **No editing:** the original report can't be changed. Anyone can add time-stamped **addenda**.
    - **Review:** the admin and Administrative / Case Managers can set the status to Open, Under review or Closed. Closing needs review notes, and every review is added to the addenda so nothing is overwritten.
    - **Report list:** open reports appear first and can be filtered by status, resident and date. The **Incident reports** button on the Log Book shows how many are still open. Each report has a print layout.
- **Admin area** (`/admin`), password protected:
  - Dashboard: who is in now, today's activity and unregistered tags.
  - Employees: add, edit, deactivate or delete people. Pick a category for each person. To fill in a badge ID, click the Tag ID box and tap the badge on the reader.
  - **Archiving someone who has left:** on their Edit page, use **Archive** and give a reason, such as their release date. All of their records stay: scans, logs, reports and audit entries can be looked up at any time. They leave the day-to-day lists and the ETA Log, can't scan, and their badge is released so it can go to someone new. Find them under the **Archived** filter on the Employees page, where **View** opens their record with links to their scan logs and activity report. **Restore** makes them active again, with their old badge if nobody else has it. Someone who is onsite, or who has an open unaccounted case, can't be archived until that's resolved.
  - Logs & Hours: filter by employee, category, date and BA/UA results (any positive, BA positive or UA positive). The results filter applies to the scans list and the scans CSV, not to hours. Each employee in the range is listed with their category, and missing offsite scans are flagged as issues.
  - Manual punches to fix a forgotten offsite scan, and deletion of bad punches.
  - CSV export of raw scans or of hours per shift, for payroll.
  - **Count time:** the head count form has a **Count Time** field, filled in with the time the form was opened. Staff can change it when they write a count up afterwards, up to 12 hours back and never in the future. The count time decides which scheduled count it covers and is what the Head Count page shows; the time it was saved is kept too.
  - **Readable CSV files:** every export except the audit log uses plain headings (*Date And Time*, *Scanned At Site*), dates as 12/31/2026 and times as 12/31/2026 08:30 (24-hour), and Yes/No. The audit log CSV keeps its raw values so its hash chain can still be checked.
- All data is kept in one SQLite file. No database server is needed.

To rename the categories or add more, edit the `CATEGORIES` list in `timeclock/db.py`. If you upgrade a database created before categories existed, everyone in it is set to Administrative / Case Managers and can be changed afterwards. Anyone stored as a Case Manager from before the two categories were merged is moved to Administrative / Case Managers when the app starts.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

ADMIN_PASSWORD='choose-a-password' python run.py
```

Open http://localhost:5000 for the kiosk and http://localhost:5000/login to sign in. There is one sign-in page for admins and staff alike: each person goes to their own start page (the admin dashboard, or the Staff Log for staff). The first time, the sign-in page asks you to create the first admin account. Enter the `ADMIN_PASSWORD` as the setup key. After that, every admin signs in with their own username and password (see [Security and audit](#security-and-audit)).

To reach the kiosk from other devices on your network (for example a tablet at the door), run it with `HOST=0.0.0.0 python run.py` and browse to `http://<server-ip>:5000`.

## Using it on a phone

Every page works in a mobile web browser (iPhone Safari, Android Chrome):

- **Menu:** on a narrow screen the navigation folds into a **☰ Menu** button.
- **Tables become cards:** each row of the logs, ETA Log, Log Book, Movement Plans and the other lists shows as its own card, with the column name beside each value. Check boxes such as BA/UA, Verified and the Secondary Log results work the same.
- **Forms:** fields stack one per line and use a 16px font, so iPhones don't zoom in when you tap one.
- **Kiosk:** the clock and scan card shrink to fit and the *Onsite now* list moves underneath. On a touch screen the tag field no longer grabs focus every second, so the on-screen keyboard only appears when you tap the field. A Bluetooth or USB keyboard-wedge reader still works once the field has been tapped.
- **Add to Home Screen:** in Safari use *Share → Add to Home Screen*; in Chrome use *⋮ → Add to Home screen* (or *Install app*). It opens full screen with its own icon, starting at the sign-in page.

**Reaching the server from a phone:**

1. Start the server so other devices can reach it: `HOST=0.0.0.0 python run.py`, or the `waitress-serve` command under *Running for real*.
2. Connect the phone to the same Wi-Fi network as the computer running the app.
3. Find that computer's local IP address (Windows: `ipconfig`; Mac: *System Settings → Wi-Fi → Details*; Linux: `hostname -I`) and open `http://<that-ip>:5000` on the phone. Allow port 5000 through the computer's firewall if the page doesn't load.

To use it from phones **outside** the building's network, put it behind a reverse proxy with HTTPS (for example Caddy or nginx with a certificate) or a secure tunnel, rather than opening port 5000 to the internet. Set a strong `ADMIN_PASSWORD` and a fixed `SECRET_KEY` first.

## Giving staff access to the Staff Log

1. In the admin area, open **Employees**, then **Edit** on the person. They must be in Administrative / Case Managers or Security Monitors.
2. Under **Staff Log login**, choose a username and a password of at least 8 characters, then click **Create login**. Each username can belong to only one person, across admin and staff logins.
3. The person signs in on the same sign-in page as admins: the **Sign In** link on the kiosk, or `/login`. The old addresses `/admin/login` and `/staff/login` open the same page.

**Badge sign-in.** On an approved kiosk (Admin, then **Kiosks**), the sign-in page also has a **Tap Your Staff Badge** box. Staff tap their badge on the reader instead of typing a username and password. Badge numbers aren't secret, so these limits apply:
- It only works on an approved kiosk. Anywhere else, staff sign in with their password.
- It only works for staff with a Staff Log login, at a kiosk at their own site. Residents' badges can't sign in.
- Staff must sign in with their password once first, to choose their own password.
- A badge sign-in ends after `BADGE_IDLE_MINUTES` (default 5) without use.
- Locked accounts stay locked, and every badge sign-in is in the audit log with the kiosk's name.

**One person at a time.** When someone signs in on a device where another person is already signed in, by badge or password, the first person is signed out. The page says so, and the audit log records it. Staff pages have a **Switch User** link for this.

Access is checked on every page load. If someone is deactivated, moved to a resident category or has their login removed, they lose access immediately, even if they are already signed in. Passwords are stored hashed, never in plain text. The admin can view the Staff Log too.

## Connecting an RFID reader

### USB "keyboard" readers (most common, about $10–30)

Most USB RFID/NFC readers (125 kHz EM4100 and 13.56 MHz MIFARE) act like a keyboard. They type the tag number and press Enter. **No driver or setup is needed:**

1. Plug the reader into the computer or tablet running the kiosk.
2. Open the kiosk page in a browser, ideally full-screen or in kiosk mode.
3. Tap a badge. The page keeps its input focused, so the scan is captured right away.

### Serial readers or a Raspberry Pi (RC522, etc.)

If your reader sends tag IDs over a serial port, or you read tags with a script, use the bridge. It forwards each tag ID to the server:

```bash
pip install pyserial
python reader_bridge.py --serial /dev/ttyUSB0 --baud 9600 --server http://localhost:5000

# or pipe any program that prints one tag ID per line:
my_rc522_reader.py | python reader_bridge.py

# with several sites, add the kiosk code of the site the reader is at
python reader_bridge.py --serial /dev/ttyUSB0 --site downtown
```

### Tag ID formatting

Tag IDs are normalised to upper case with spaces, colons and dashes removed. This means `04:a3:2f:9c` and `04A32F9C` count as the same tag. Some readers print the ID in decimal and others in hex. Register each badge by scanning it with the same reader the kiosk uses.

## Configuration

Set these as environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_PASSWORD` | `admin` | One-time setup key for creating the first admin account. It can't be used to sign in once an admin exists. **Change it.** |
| `ADMIN_PASSWORD_2` | (none) | An optional second setup key. Either key can create the first admin account. |
| `DEBOUNCE_SECONDS` | `10` | Ignore repeat scans of the same tag within this window |
| `SCAN_API_KEY` | *(empty)* | Lets readers that don't use the kiosk page (`reader_bridge.py`) send scans, with the header `X-Scan-Key`. Needed for them once scans are limited to approved kiosks; setting it also turns that limit on. It's never sent to the kiosk page. |
| `TIMECLOCK_INSTANCE` | `instance` | Folder for the database, `secret_key`, photos and backup settings. Keep it outside OneDrive, Dropbox or any folder that syncs to the cloud |
| `TIMECLOCK_DB` | `instance/timeclock.db` | Path to the SQLite database |
| `COMPANY_NAME` | `S.Monitor Solutions` | Shown on the kiosk and in the header |
| `SECRET_KEY` | auto-generated | Session signing key. It is saved to `instance/secret_key` if not set. |
| `KIOSK_IDLE_SECONDS` | `120` | In a browser tab that opened the kiosk, other pages go back to the kiosk after this long untouched. `0` turns it off. |
| `HD_CONTACT_HOURS` | `4` | Flag Home Detention Residents not reached within this many hours |
| `HOST` / `PORT` | `127.0.0.1` / `5000` | Where the server listens |

Accountability and security settings (see [Resident accountability](#resident-accountability) and [Security and audit](#security-and-audit)):

| Variable | Default | Purpose |
|---|---|---|
| `COUNT_TIMES` | `00:00,04:00,08:00,12:00,16:00,20:00` | Headcount times (24h) for sites that don't set their own |
| `COUNT_WINDOW_MINUTES` | `30` | How long after a scheduled time a count can still be done before it's missed |
| `MED_WINDOW_MINUTES` | `60` | Minutes before and after a scheduled medication time that the dose is due; after that it's overdue |
| `MIN_APP_VERSION` | `1.0` | Oldest iOS app version this server supports; older apps are asked to update from TestFlight |
| `IOS_APP_ID` | *(blank)* | `TEAMID.bundle.id` of the iOS app, so links to this site open in the app (see docs/testflight.md) |
| `HOME_INSPECT_DAYS` | `30` | Days after its last Verified inspection that an approved residence is due again |
| `EMPLOYMENT_VERIFY_DAYS` | `30` | Days after its last Verified check that a verified job is due again |
| `SESSION_IDLE_MINUTES` | `15` | Sign out after this many minutes without activity. Background refreshes don't count as activity. |
| `BADGE_IDLE_MINUTES` | `5` | Minutes without use before a badge sign-in on a kiosk ends |
| `SESSION_MAX_HOURS` | `12` | Sign out this many hours after signing in, whatever the activity |
| `LOCKOUT_ATTEMPTS` | `5` | Failed sign-ins in a row before the account is locked |
| `LOCKOUT_MINUTES` | `15` | How long a locked account stays locked (an admin can unlock it sooner) |
| `PASSWORD_MIN_LENGTH` | `12` | Minimum length for new passwords |
| `FORCE_PASSWORD_CHANGE` | `1` | When an admin sets someone's password, that person must choose a new one at first sign-in |
| `LOGIN_BANNER` | Privacy Act notice | System-use notice shown on every sign-in page. Users must tick "I accept" to sign in. |
| `PRIVACY_CONTACT` | *(blank)* | Who to contact with questions, shown on the public privacy policy (`/privacy`) and terms (`/terms`). Blank tells people to ask their facility. The wording is in `timeclock/templates/privacy.html` and `terms.html` |
| `SECURE_COOKIES` | `0` | Set to `1` when served over HTTPS, so session cookies are only sent over HTTPS (also turns on HSTS) |
| `TRUST_PROXY` | `0` | Set to `1` behind a reverse proxy (nginx, IIS, a load balancer, a Cloudflare Tunnel) so the audit log records the real client address. Behind Cloudflare it uses the `CF-Connecting-IP` header, believed only on connections from the same computer |

All times are shown on a 24-hour clock (for example 07:30 and 18:45). Timestamps use the local time of the server machine, so make sure its clock and time zone are correct.

## API

Scans are accepted from approved kiosks, or with the `X-Scan-Key` header (see `SCAN_API_KEY`).

`POST /api/scan` with `{"uid": "04A32F9C", "site": "downtown"}` (JSON or form). `site` is the kiosk code of the site where the scan happened. Without it, the scan is recorded at the person's own site. It returns:

```json
{"status": "in", "name": "Maria Lopez", "direction": "IN", "time": "2026-11-27T08:01:05", "uid": "04A32F9C"}
```

Internally, and in the API, onsite is stored as `IN` and offsite as `OUT`. `status` is one of `in`, `out` (includes `shift_seconds`), `duplicate`, `unknown`, `inactive` or `invalid`.

`GET /api/present?site=downtown` lists the people currently onsite at that site (all sites if `site` is left out). It only answers approved kiosks and people who are signed in.

## Resident accountability

**Accountability** in the top bar (all staff and the admin).

**Headcounts.** Each site has its own scheduled count times (**Sites → Edit → Headcount times**, e.g. `00:00, 03:00, 06:00, 12:00, 18:00, 22:00`). Sites that don't set their own use `COUNT_TIMES`. A count is due from 15 minutes before a scheduled time until `COUNT_WINDOW_MINUTES` after it. After that it is missed.

- While a count is due, a **Count due** alert shows at the top of every page for staff at that site.
- A missed count stays in the alert bar until the next count is done, and is shown as MISSED on the daily report. Slots before a site's first count aren't counted as missed.
- The count sheet lists every active In House Resident of the site. Next to each name it shows what the scans say (Onsite, Offsite with destination and due-back time, overdue).
- Staff see each resident in person and mark them **Present**, **Out, authorized** or **Unaccounted**. Every resident must be marked.
- Saved counts can't be edited. The count page lists differences from the scans, for example someone marked present who never scanned back Onsite.
- A count outside a scheduled window (a recount or an emergency count) is saved as an extra count.

**Beds and rooms** (*Beds And Rooms* tab, `/accountability/beds`). Admins and Administrative / Case Managers add the rooms under **Set Up Rooms**; all staff can assign beds.

- Drag an In House Resident onto a bed. On a touch screen, tap the resident and then the bed. Dropping onto a taken bed offers to swap the two.
- Flag a resident as in **Isolation** or **Quarantine**, and set rooms aside for it. The app warns before mixing flagged and unflagged residents, or men and women, in one room. The audit log records any warning that was overridden.
- A resident who is archived, transferred or no longer In House gives up their bed automatically. Past assignments are kept.

**Printable rosters** (buttons on the same page). Each opens the print window with the latest data:

- **Fire Drill**: everyone expected in the building, with tick boxes: residents by room, staff and others scanned Onsite, and visitors signed in.
- **Headcount**: residents by room and bed, with what the scans say. Also on the count sheet.
- **24-Hour Headcount**: the same list with a column for each of the site's scheduled count times.

Paper sheets don't replace the count in the app: enter each count under Accountability. Rosters show isolation and quarantine flags but never the reason.

**Visitor Log** (*Visitor Log* tab, `/accountability/visitors`). Sign visitors to In House Residents in and out: who they are, who they're seeing and which ID was checked (its number isn't kept). Entries can't be edited or deleted; the admin can void one with a reason and export the log as CSV. Visiting a resident in isolation or quarantine has to be confirmed.

**Unaccounted resident cases.** Marking a resident Unaccounted opens a case. Cases can also be opened with **Report unaccounted** on an overdue ETA Log entry, or by hand from the Accountability page.

- Opening a case files an incident report (Absconding / unaccounted for, High severity) and adds a Log Book entry.
- Staff record each step with its time and a note: building search, calls to the resident, employer and family, and notifications to the supervisor, the RRM, the U.S. Marshals, local police and the probation officer. Each step is also added to the incident report, so the report holds the full timeline.
- **Report escape** records that the escape was reported to the BOP.
- **Close case** records the outcome (count error, located on an authorized absence, returned, taken into custody).
- Open cases show in the alert bar until they are closed. Only one open case per resident.
- The step list and wording are in `timeclock/accountability.py` (`STEPS`). Check them, and the notification deadlines, against your contract's Statement of Work and your escape procedure.

**Reports.** **Reports** in the top bar, for the admin and Administrative / Case Managers. Opening a report is recorded in the audit log.

- **Daily accountability report** (one site, one day):
  - population, and every scheduled count (done, missed or upcoming) plus extra counts;
  - departures and returns, with late returns and departures without an approved plan flagged;
  - BA/UA results, Secondary Log entries, incidents and unaccounted cases;
  - signature lines for "prepared by" and "reviewed by". Print it or save it as PDF from the browser.
- **Resident summary** (date range): one row per resident with departures, departures without a plan, late returns and total minutes late, times unaccounted at a count, cases, escapes, BA/UA tests and positives, Secondary Log flags and incidents. Print it, or export it to CSV.
- **Resident activity report** (one resident, date range): everything above in detail, plus movement plans.

## Medications

**Medications** in the top bar lists each resident with their number of current medications, controlled substances and allergies. Search by resident or medication name. Each resident's page shows:

- allergies and medication notes;
- current medications: name, strength, dose, route, how often and at what times, the reason or condition, prescriber, pharmacy and Rx number, start and end dates, whether it's a controlled substance, whether staff hold it or the resident keeps it, and instructions;
- discontinued medications, with when, by whom and why;
- the full change history. Each page can be printed.

**Who can do what.** All staff and the admin can view, because Security Monitors often observe residents taking medication. Only the admin and Administrative / Case Managers can add, change or discontinue (`EDITOR_CATEGORIES` in `timeclock/medications.py`). Staff only see residents of their own site.

**How it's made auditable**

- **Nothing is deleted.** A medication that stops is discontinued with a reason and stays on the record. The database refuses deletes from the medication tables.
- **Every change has a reason.** Adding, changing or discontinuing a medication, or changing allergies, requires a reason, e.g. "Dose increased per Dr. Lee, new Rx 12/02".
- **Every version is kept.** Each change saves a numbered version with who, when, the reason, what changed (before and after) and a full copy of the record. Database triggers refuse any edit or delete of that history, so every earlier version can be shown exactly as it was.
- **Changes, views and exports are in the audit log.** Every change is recorded. So is each time someone opens a resident's medication record, because it is health information, and every CSV export. The audit log is hash-chained (see below).

**Export.** **Export CSV** on the Medications page (editors only) lists every medication, current and discontinued, with allergies and its latest version.

### Medication administration log

The **Med Log** tab under **Medications** (`/medications/log`) shows the day's doses for every resident with medications, with their allergies.

- **Scheduled doses.** Each medication's times (e.g. `08:00, 20:00`) are its scheduled doses. A dose shows as **Due now** from `MED_WINDOW_MINUTES` (default 60) before its time. It becomes **Overdue** that many minutes after. Overdue doses from the last 24 hours show in the alert bar until they're recorded.
- **Recording a dose.** Staff record each dose as **Taken**, **Refused**, **Held** or **Not available**, with the time given, the dose and a note. The note is required for anything but Taken. The recording screen shows the resident's allergies and the medication's instructions. Each dose can be recorded once.
- **As-needed (PRN) and unscheduled doses** can be recorded at any time and need a reason.
- **Corrections.** Entries can't be edited or deleted, which database triggers enforce. A wrong entry is voided with a reason. It stays in the log, struck through, and the dose can be recorded again. An entry recorded more than an hour after the dose is marked as a late entry.
- **Resident administration record.** **Administration record** on a resident's medication page is a printable record for a date range. Per medication it shows scheduled doses, taken, refused, held, not available, not recorded and PRN doses, followed by every entry including voided ones.
- **Controlled substance counts.** **Medications → Controlled Counts** lists each controlled medication held by staff. Staff count it with a witness, who must be a different person, for example at each shift change.
  - The app works out the expected amount: the last count, plus any amount received, minus the doses recorded as Taken since. This uses the number at the start of the dose, so "2 films" counts as 2.
  - A count that doesn't match needs a note and is flagged as a discrepancy.
  - Counts are append-only.
- **Audit log.** Every dose, void and count is recorded.

All staff can record doses and counts and void entries. All of it goes in the audit log under their name.

## Home inspections and employment verifications

**Verifications** in the top bar keeps each resident's residences (home inspections) and employers (employment verifications), the notices given about them, and every inspection visit and verification contact.

- **Residences and employers.** For a residence: the address, phone, sponsor or householder and their relationship, other people living there, and the purpose (home confinement, release residence, home pass). For a job: the employer, work address, phone, supervisor and title, position, schedule, pay rate and start date. Changes need a reason, and the before and after values go in the audit log.
- **Notices.** Each record has a notice section. For a home, the sponsor is told that staff may inspect the home at any time, announced or not. For a job, the employer is told that the resident is in federal custody at a Residential Reentry Center and that employment will be verified by phone and site visits. Staff record who was told, the date, how, and whether they acknowledged it. Records without a notice are flagged **Not given**.
- **Verifications.** Each inspection visit or verification contact records the date and time, how it was done (home visit, unannounced visit, site visit, phone call, pay stub and so on), who staff spoke with, a checklist answered Yes, No or N/A, the result and notes.
  - Home checklist: address matches the release plan, sponsor present and agrees, no weapons, no alcohol or illegal drugs, other occupants identified, a working phone for location monitoring, suitable living space.
  - Employment checklist: employment confirmed, hours match the schedule, position and pay match, employer aware of the resident's status.
  - A result of **Verified** isn't allowed when any checklist answer is No. **Discrepancy found** and **Unable to verify** need a note.
  - Verifications can't be edited or deleted, which database triggers enforce. A wrong entry is voided with a reason and stays on the record, struck through.
- **Status.** Pending, then **Approved** (home) or **Verified** (job) once there is at least one Verified result. **Denied**, **Not verified**, **No longer used** and **Job ended** close the record; it stays on file. Each status change needs a reason.
- **Due now.** Pending records, and approved or verified ones whose last Verified result is older than `HOME_INSPECT_DAYS` or `EMPLOYMENT_VERIFY_DAYS` (default 30 each), are listed under **Due now**. Voiding the last good verification makes a record due again.
- **Export.** **Export CSV** lists every record with its status, last verification and notice count.

All staff can record notices and verifications. Only Administrative / Case Managers and the admin can add or change residences and employers, set their status or export. Every action goes in the audit log under the person's name. A resident with a verification record can't be deleted, only deactivated.

## Security and audit

These controls follow common practice for systems that hold information about people in federal custody or supervision (the Privacy Act of 1974 and NIST SP 800-53 style controls). They help with a Bureau of Prisons (BOP) review, but no software is "BOP approved" by itself. See [What you still need to do](#what-you-still-need-to-do).

**Individual accounts.** Every admin has their own account (**Admins** in the top bar). Staff sign in with their own username and password. There are no shared logins, so every action is tied to a person. Admins can deactivate an account, unlock it or reset its password. Deactivating someone, or moving them out of a staff category, ends their access straight away.

**Passwords.** New passwords must be at least 12 characters, can't be a common password and can't contain the person's name or username. Passwords are stored as salted hashes, never in plain text. A password set by an admin must be changed at first sign-in. Anyone can change their own password from the link with their name in the top bar.

**Lockout.** After 5 failed sign-ins in a row the account is locked for 15 minutes. Admins see locked accounts and can unlock them.

**Sessions.** Sign-ins end after 15 minutes without activity and 12 hours at most. Cookies are HttpOnly and SameSite, and Secure when `SECURE_COOKIES=1`. Every form carries a CSRF token.

**System-use notice.** Each sign-in page shows a Privacy Act notice that must be accepted. Change the wording with `LOGIN_BANNER`.

**Signing out.** Signing out, timing out or changing a password ends that sign-in on the server, so a copied browser cookie stops working too. A password change signs the account out on every other device; an admin setting a password, removing a staff login or deactivating an admin does the same.

**Audit log.** **Audit Log** in the top bar lists every sign-in, failed sign-in, lockout, sign-out, password change, account change, record created, changed or voided, site change and export. It also records who viewed BA/UA results, medication records and reports (once per 10 minutes for the same page). Each entry has who, when, the client address, the site and the details (before and after values for changes). You can filter and export it to CSV.

- The log can't be edited or deleted from the app. Database triggers refuse any change to an existing entry.
- Each entry carries a SHA-256 fingerprint chained to the one before it. **Verify integrity** recomputes the chain and reports the first entry that doesn't match, which detects edits made directly to the database file.

**Records are voided, not deleted.** Scans and Secondary Log entries are voided with a reason. They stay in the logs, struck through and marked VOID, and are left out of hours, onsite counts, the ETA Log and alerts. Movement plans are cancelled rather than deleted. Incident reports can't be edited after filing, only added to with addenda and reviews. People with records can only be deactivated, not deleted.

**Site separation.** Staff only see the people and records of their own site. Requests for another site's records get "not found".

**Security headers.** Every page sends a Content Security Policy and the X-Frame-Options, X-Content-Type-Options, Referrer-Policy and Permissions-Policy headers, plus HSTS over HTTPS. Pages are marked no-store, so a shared computer's browser cache doesn't keep them.

### What you still need to do

The app can't do these by itself. They are usually checked in a BOP or contract security review:

- **HTTPS.** Run it behind a web server with a TLS certificate (nginx, Caddy or IIS) and set `SECURE_COOKIES=1` (and `TRUST_PROXY=1`). Don't expose plain HTTP outside the building's network.
- **The server.** Use a supported, patched OS with disk encryption, a firewall and antivirus. Keep the database and `instance/secret_key` readable only by the account that runs the app.
- **Backups.** Make encrypted, automatic daily backups of `instance/timeclock.db`, keep copies off-site and test restoring them. [docs/r2-backups.md](docs/r2-backups.md) sets this up with Cloudflare R2.
- **Retention.** Keep records for the period your contract and the federal records schedules require. The app never deletes them.
- **Your contract.** Check the residential reentry Statement of Work (SOW) for your contract. It sets the exact requirements for accountability, documentation and reporting.
- **Security assessment.** BOP or your contracting officer may require an assessment or authorization before the system holds inmate data. Use this section to describe the controls. Use the audit export and **Verify integrity** as evidence.
- **Account reviews.** Review the **Admins** and **Employees** lists regularly and deactivate people who have left.

## Running for real

`python run.py` uses Flask's built-in server, which is fine for a single kiosk on a small network. For something sturdier, use a production server:

```bash
waitress-serve --listen=0.0.0.0:5000 --call timeclock:create_app
```

Back up `instance/timeclock.db` regularly. It holds all your records.


### iPhone and iPad app (TestFlight)

`ios/` holds a small iOS app that opens the web app full screen. A GitHub workflow builds it on a GitHub-hosted Mac and uploads it to TestFlight, so you don't need a Mac. [docs/testflight.md](docs/testflight.md) covers the setup: an Apple Developer account, an App Store Connect API key, the GitHub settings, and inviting testers. The app and the web app work together. The web app knows when it's in the app, and the audit log records entries made from it. The server can require testers to update an old app. Links to the site can open in the app.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```
