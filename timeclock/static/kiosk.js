// Kiosk page. Most USB RFID readers act as a keyboard: they "type" the tag ID
// and press Enter. We keep the input focused so every scan lands in it.
(function () {
  const input = document.getElementById("uid");
  const form = document.getElementById("scan-form");
  const card = document.getElementById("card");
  const title = document.getElementById("card-title");
  const sub = document.getElementById("card-sub");
  const cat = document.getElementById("card-cat");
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

  function show(state, t, s, r) {
    card.className = "scan-card " + state;
    title.textContent = t;
    sub.textContent = s;
    // Category label for the person who scanned (hidden when there's no person).
    cat.hidden = !(r && r.category_label);
    cat.className = "scan-cat cat" + (r && r.category ? " cat-" + r.category : "");
    cat.textContent = (r && r.category_label) || "";
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => show("idle", "Scan your tag",
      "Hold your RFID badge to the reader to clock in or out"), 5000);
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
    if (!uid || busy) return;
    busy = true;
    try {
      const headers = { "Content-Type": "application/json" };
      if (window.SCAN_KEY) headers["X-Scan-Key"] = window.SCAN_KEY;
      const res = await fetch(window.SCAN_URL, { method: "POST", headers, body: JSON.stringify({ uid }) });
      const r = await res.json();
      switch (r.status) {
        case "in":
          show("in", `Welcome, ${r.name}`, `Clocked IN at ${timeOf(r.time)}`, r); beep(true); break;
        case "out":
          show("out", `Goodbye, ${r.name}`, `Clocked OUT at ${timeOf(r.time)}`, r); beep(true); break;
        case "duplicate":
          show("warn", `${r.name}, you're already clocked ${r.direction.toLowerCase()}`, r.message, r); beep(false); break;
        case "unknown":
          show("error", "Tag not recognized", `Tag ${r.uid} · ${r.message}`); beep(false); break;
        default:
          show("error", "Scan failed", r.message || "Please try again"); beep(false);
      }
      loadPresent();
    } catch (e) {
      show("error", "Can't reach the server", "Check the network and try again"); beep(false);
    } finally {
      busy = false;
    }
  }

  async function loadPresent() {
    try {
      const list = await (await fetch(window.PRESENT_URL)).json();
      document.getElementById("present-count").textContent = list.length;
      const ul = document.getElementById("present");
      ul.innerHTML = "";
      if (!list.length) {
        const li = document.createElement("li");
        li.className = "empty"; li.textContent = "Nobody is clocked in";
        ul.appendChild(li);
      }
      for (const p of list) {
        const li = document.createElement("li");
        const n = document.createElement("span"); n.textContent = p.name;
        const c = document.createElement("small"); c.className = "cat cat-" + p.category; c.textContent = p.category_label;
        n.append(document.createElement("br"), c);
        const t = document.createElement("span"); t.className = "since"; t.textContent = "since " + timeOf(p.since);
        li.append(n, t); ul.appendChild(li);
      }
    } catch (e) { /* ignore, retry on next poll */ }
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const uid = input.value.trim();
    input.value = "";
    scan(uid);
  });

  // Keep focus on the input so reader keystrokes are never lost.
  function refocus() { if (document.activeElement !== input) input.focus(); }
  document.addEventListener("click", (e) => { if (!e.target.closest("a")) refocus(); });
  setInterval(refocus, 1000);

  tick(); setInterval(tick, 1000);
  loadPresent(); setInterval(loadPresent, 15000);
  refocus();
})();
