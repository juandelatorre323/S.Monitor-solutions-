// Pop-up notice on staff and admin pages when a resident scans in. Lists recent scan-ins at
// this site that have no BA/UA result yet; each opens that resident's check-in page.
// A notice goes away once BA/UA is recorded, after CHECKIN_ALERT_MINUTES, or when dismissed.
(function () {
  const box = document.getElementById("checkin-toasts");
  if (!box) return;
  const KEY = "checkinDismissed";
  const pad = (n) => String(n).padStart(2, "0");
  const dismissed = () => { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch (e) { return []; } };
  const dismiss = (id) => {
    const ids = dismissed().filter((x) => x !== id).concat(id).slice(-200);
    localStorage.setItem(KEY, JSON.stringify(ids));
  };
  let shown = null;   // ids shown after the first poll: only later ones chime

  function chime() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = 740; g.gain.value = 0.12;
      o.connect(g); g.connect(ctx.destination);
      o.start(); o.stop(ctx.currentTime + 0.2);
    } catch (e) { /* audio not available */ }
  }

  async function poll() {
    let list;
    try {
      const res = await fetch(box.dataset.url, { headers: { Accept: "application/json" } });
      if (!res.ok || !(res.headers.get("Content-Type") || "").includes("json")) return;   // signed out
      list = await res.json();
    } catch (e) { return; }
    const hide = dismissed();
    list = list.filter((c) => !hide.includes(c.id) && location.pathname !== c.url);
    if (shown && list.some((c) => !shown.includes(c.id))) chime();
    shown = list.map((c) => c.id);
    box.innerHTML = "";
    for (const c of list) {
      const d = new Date(c.time);
      const t = document.createElement("div");
      t.className = "checkin-toast";
      t.setAttribute("role", "status");
      const a = document.createElement("a");
      a.href = c.url;
      const name = document.createElement("strong"); name.textContent = c.name;
      const cat = document.createElement("small"); cat.className = "cat cat-" + c.category; cat.textContent = c.category_label;
      const sub = document.createElement("span");
      sub.textContent = `Scanned in at ${pad(d.getHours())}:${pad(d.getMinutes())} · Open BA/UA and Secondary Log →`;
      a.append(name, " ", cat, sub);
      const x = document.createElement("button");
      x.type = "button"; x.className = "link"; x.textContent = "×";
      x.setAttribute("aria-label", `Dismiss ${c.name}'s scan-in notice`);
      x.addEventListener("click", () => { dismiss(c.id); t.remove(); });
      t.append(a, x);
      box.appendChild(t);
    }
  }

  poll();
  setInterval(poll, 10000);
})();
