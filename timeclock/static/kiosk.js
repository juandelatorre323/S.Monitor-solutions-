// Kiosk page. Most USB RFID readers act as a keyboard: they "type" the tag ID and press Enter,
// far faster than a person can. Such bursts count as a scan anywhere on the page; a number typed by
// hand only counts in the Type Badge Number box.
// The server also refuses scans from any device an admin hasn't approved (kiosks.py).
(function () {
  const input = document.getElementById("uid");
  const typedForm = document.getElementById("typed-form");    // only on devices that may scan
  const typed = document.getElementById("typed-uid");
  const card = document.getElementById("card");
  const title = document.getElementById("card-title");
  const sub = document.getElementById("card-sub");
  const cat = document.getElementById("card-cat");
  const alertBox = document.getElementById("card-alert");
  let resetTimer = null;
  let busy = false;

  function pad(n) { return String(n).padStart(2, "0"); }

  function tick() {
    const d = new Date();
    document.getElementById("clock").textContent =
      `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    document.getElementById("date").textContent = d.toLocaleDateString(undefined,
      { weekday: "long", year: "numeric", month: "long", day: "numeric" });
  }

  function timeOf(ts) {
    const d = new Date(ts);
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function lateText(m) {
    const h = Math.floor(m / 60), mm = m % 60;
    return h ? `${h}h ${pad(mm)}m late` : `${mm} min late`;
  }

  // Overdue list on the scan card, shown when a Security Monitor or Administrative / Case Manager scans their badge.
  function showOverdue(list) {
    alertBox.hidden = !list;
    alertBox.innerHTML = "";
    if (!list) return;
    const head = document.createElement("strong");
    head.textContent = list.length ? `⚠ ${list.length} resident${list.length === 1 ? "" : "s"} overdue`
                                   : "✓ No residents overdue";
    alertBox.className = "card-alert " + (list.length ? "bad" : "good");
    alertBox.appendChild(head);
    for (const o of list) {
      const row = document.createElement("div");
      row.textContent = `${o.name} · ${lateText(o.minutes_late)}${o.verified ? " · verified" : ""}`;
      alertBox.appendChild(row);
    }
  }

  // Check-in panel: a resident who scans in while staff are signed in here gets their BA/UA and
  // Secondary Log page over the kiosk. Scans keep working while it's open; the bar shows the latest.
  const panel = document.getElementById("checkin-panel");
  const frame = document.getElementById("checkin-frame");
  const status = document.getElementById("checkin-status");
  function openCheckin(url) {
    frame.src = url;
    panel.hidden = false;
  }
  function closeCheckin() {
    panel.hidden = true;
    frame.removeAttribute("src");
    refocus();
  }
  document.getElementById("checkin-close").addEventListener("click", closeCheckin);
  window.addEventListener("message", (e) => {
    if (e.origin === window.location.origin && e.data && e.data.type === "checkin-done") closeCheckin();
  });
  // Staff typing in the panel (note, time) keep the keyboard; otherwise the scan field gets it.
  function typingInPanel() {
    if (panel.hidden) return false;
    try {
      const el = frame.contentDocument && frame.contentDocument.activeElement;
      return !!el && el.matches("input:not([type=checkbox]), select, textarea");
    } catch (e) { return false; }
  }

  function show(state, t, s, r, holdMs) {
    card.className = "scan-card " + state;
    title.textContent = t;
    sub.textContent = s;
    if (state !== "idle") { status.textContent = `${t} · ${s}`; status.className = "checkin-status " + state; }
    // Category label for the person who scanned (hidden when there's no person).
    cat.hidden = !(r && r.category_label);
    cat.className = "scan-cat cat" + (r && r.category ? " cat-" + r.category : "");
    cat.textContent = (r && r.category_label) || "";
    showOverdue(r && r.overdue);
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => window.CAN_SCAN
      ? show("idle", "Scan Badge", "Hold Your RFID Badge To The Reader To Go Onsite Or Offsite")
      : show("idle", "Scanning Is Off Here", "This Device Isn't An Approved Kiosk. Scan Your Badge At The Kiosk."),
      holdMs || 5000);
  }

  function beep(ok) {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = ok ? 880 : 220;
      g.gain.value = 0.15;
      o.connect(g); g.connect(ctx.destination);
      o.start(); o.stop(ctx.currentTime + (ok ? 0.15 : 0.4));
    } catch (e) { /* audio not available */ }
  }

  async function scan(uid) {
    if (!uid || busy || !window.CAN_SCAN) return;
    busy = true;
    try {
      const headers = { "Content-Type": "application/json" };
      const res = await fetch(window.SCAN_URL, { method: "POST", headers, body: JSON.stringify({ uid, site: window.SITE }) });
      const r = await res.json();
      switch (r.status) {
        case "in":
          show("in", `Welcome, ${r.name}`, `Onsite At ${timeOf(r.time)}`, r, hold(r)); beep(true);
          if (r.checkin_url) openCheckin(r.checkin_url);
          break;
        case "out":
          show("out", `Goodbye, ${r.name}`, `Offsite At ${timeOf(r.time)}`, r, hold(r)); beep(true); break;
        case "duplicate":
          show("warn", `${r.name}, you're already ${r.direction_label.toLowerCase()}`, r.message, r, hold(r)); beep(false); break;
        case "unknown":
          show("error", "Tag Not Recognized", `Tag ${r.uid} · ${r.message}`); beep(false); break;
        default:
          show("error", "Scan Failed", r.message || "Please Try Again"); beep(false);
      }
      loadPresent();
    } catch (e) {
      show("error", "Can't Reach The Server", "Check The Network And Try Again"); beep(false);
    } finally {
      busy = false;
    }
  }

  // Keep the card up longer when it's showing overdue residents to a monitor.
  function hold(r) { return r.overdue && r.overdue.length ? 15000 : 5000; }

  // Live overdue banner (only when a Security Monitor, Administrative / Case Manager or the admin is signed in here).
  let lastOverdueIds = null;
  function alarm() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      [0, 0.25, 0.5].forEach((t) => {
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.frequency.value = 660; g.gain.value = 0.2;
        o.connect(g); g.connect(ctx.destination);
        o.start(ctx.currentTime + t); o.stop(ctx.currentTime + t + 0.15);
      });
    } catch (e) { /* audio not available */ }
  }
  async function loadOverdue() {
    const banner = document.getElementById("overdue-banner");
    if (!window.OVERDUE_URL || !banner) return;
    try {
      const res = await fetch(window.OVERDUE_URL);
      if (!res.ok) { banner.hidden = true; return; }   // signed out elsewhere
      const list = (await res.json()).overdue;
      banner.hidden = !list.length;
      document.getElementById("overdue-title").textContent =
        `⚠ ${list.length} resident${list.length === 1 ? "" : "s"} overdue`;
      document.getElementById("overdue-names").textContent =
        list.map((o) => `${o.name} (${lateText(o.minutes_late)})`).join(" · ");
      const ids = list.map((o) => o.id);
      if (lastOverdueIds && ids.some((id) => !lastOverdueIds.includes(id))) alarm();
      lastOverdueIds = ids;
    } catch (e) { /* retry on next poll */ }
  }

  async function loadPresent() {
    if (!window.PRESENT_URL) return;             // names are hidden on this device
    try {
      const res = await fetch(window.PRESENT_URL);
      if (res.status === 403) { location.reload(); return; }   // signed out, or no longer an approved kiosk
      const list = await res.json();
      document.getElementById("present-count").textContent = list.length;
      const ul = document.getElementById("present");
      ul.innerHTML = "";
      if (!list.length) {
        const li = document.createElement("li");
        li.className = "empty"; li.textContent = "Nobody Is Onsite";
        ul.appendChild(li);
      }
      for (const p of list) {
        const li = document.createElement("li");
        const n = document.createElement("span"); n.textContent = p.name;
        const c = document.createElement("small"); c.className = "cat cat-" + p.category; c.textContent = p.category_label;
        n.append(document.createElement("br"), c);
        const t = document.createElement("span"); t.className = "since"; t.textContent = "Since " + timeOf(p.since);
        li.append(n, t); ul.appendChild(li);
      }
    } catch (e) { /* ignore, retry on next poll */ }
  }

  // Badge reader input: a burst of at least MIN_LENGTH keys, none more than MAX_GAP ms apart,
  // ending in Enter. A pause of a second starts over, so a stray key can't spoil the next scan.
  const MAX_GAP = 100, RESET_GAP = 1000, MIN_LENGTH = 4;
  let buf = "", byHand = false, lastKey = 0;
  document.addEventListener("keydown", (e) => {
    if (!e.isTrusted || e.ctrlKey || e.altKey || e.metaKey) return;
    if (typed && e.target === typed) return;                  // its form submits it, reader or hand
    if (e.key !== "Enter" && e.key.length !== 1) return;      // Shift, arrows, Tab...
    const gap = e.timeStamp - lastKey;
    lastKey = e.timeStamp;
    if (gap > RESET_GAP) { if (e.key !== "Enter") buf = ""; byHand = e.key === "Enter"; }
    else if (buf && gap > MAX_GAP) byHand = true;
    if (e.repeat) byHand = true;                               // a key held down
    if (e.key !== "Enter") { buf = (buf + e.key).slice(-64); return; }
    if (!buf) return;                                          // Enter on a link or button
    e.preventDefault();
    const uid = buf.trim(), ok = !byHand && uid.length >= MIN_LENGTH;
    buf = ""; byHand = false; lastKey = 0;
    if (ok) scan(uid);
    else if (window.CAN_SCAN) {
      show("error", "Scan Your Badge", "Or Type Its Number In The Box Below"); beep(false);
    }
  });

  // The Type Badge Number box. Left alone for 15 seconds it's cleared and gives the keyboard back, so a
  // half-typed number never gets mixed into the next person's scan.
  if (typedForm) {
    let idle = null;
    const done = () => { clearTimeout(idle); typed.value = ""; typed.blur(); refocus(); };
    const wait = () => { clearTimeout(idle); idle = setTimeout(done, 15000); };
    typed.addEventListener("focus", wait);
    typed.addEventListener("input", wait);
    typedForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const uid = typed.value.trim();
      done();
      scan(uid);
    });
  }

  // Keep focus on this page (not the check-in panel or a link) so reader keystrokes are never lost.
  // The field is read-only, so it doesn't pop up the on-screen keyboard on tablets.
  function refocus() { if (document.activeElement !== input && document.activeElement !== (typed || input) && !typingInPanel()) input.focus({ preventScroll: true }); }
  document.addEventListener("click", (e) => { if (!e.target.closest("a, #typed-form")) refocus(); });
  // Ticking a box in the panel hands the keyboard straight back to the scan field.
  frame.addEventListener("load", () => {
    try { frame.contentDocument.addEventListener("click", () => setTimeout(refocus, 0)); } catch (e) { /* not loaded */ }
  });
  setInterval(refocus, 1000);

  tick(); setInterval(tick, 1000);
  loadPresent(); setInterval(loadPresent, 15000);
  loadOverdue(); setInterval(loadOverdue, 30000);
  // Live updates: a scan at another kiosk, a manual punch or a void shows here within seconds
  // instead of waiting for the next 15-second refresh.
  let seen = JSON.parse(document.body.dataset.liveVersion || "{}").logs;
  setInterval(async () => {
    if (!document.body.dataset.liveUrl || document.hidden) return;
    try {
      const v = (await (await fetch(document.body.dataset.liveUrl, { cache: "no-store" })).json()).logs;
      if (v !== seen) { seen = v; loadPresent(); loadOverdue(); }
    } catch (e) { /* retry on next poll */ }
  }, 3000);
  refocus();
})();
