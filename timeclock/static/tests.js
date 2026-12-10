// Saves result check boxes (BA/UA on scans, Secondary Log results) as soon as they
// change. Boxes sharing a name are mutually exclusive; unticking all means "not set".
// The cell is highlighted when a box marked data-flag is ticked.
(function () {
  // Live updates run the page's scripts again on new content; this one listens on the whole
  // document, so it must only be set up once.
  if (window.testsBoxesReady) return;
  window.testsBoxesReady = true;
  function fmt(ts) {
    const d = new Date(ts), p = (n) => String(n).padStart(2, "0");
    const day = d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "2-digit", year: "numeric" });
    return `${day}  ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  document.addEventListener("change", async (e) => {
    const box = e.target;
    if (!box.matches(".tests-cell input[type=checkbox]")) return;
    const form = box.form;
    // Some logs (the Call Log) always need a result: a ticked box can't be unticked, only switched.
    if (!box.checked && "required" in form.dataset) { box.checked = true; return; }
    if (box.checked) {
      for (const other of form.elements) {
        if (other !== box && other.name === box.name) other.checked = false;
      }
    }
    const cell = box.closest("td");
    cell.classList.toggle("positive",
      [...form.elements].some((x) => x.name === box.name && "flag" in x.dataset && x.checked));

    const data = new FormData(form);
    for (const x of form.elements) if (x.type === "checkbox" && !data.has(x.name)) data.set(x.name, "");
    const meta = document.getElementById(form.dataset.meta);
    meta.classList.remove("bad");
    try {
      const res = await fetch(form.action, { method: "POST", body: data, headers: { "X-Requested-With": "fetch" } });
      const r = await res.json();
      if (!res.ok || !r.ok) throw new Error(r.message || "Save failed");
      // A new or changed UA result needs a second staff member's verification: reload to show its form.
      if (r.ua_changed && r.ua) { location.reload(); return; }
      meta.innerHTML = "";
      meta.append(r.by, document.createElement("br"));
      const s = document.createElement("small"); s.textContent = fmt(r.at) + " · saved"; meta.append(s);
    } catch (err) {
      meta.textContent = "Not saved: " + err.message + ". Reload and try again.";
      meta.classList.add("bad");
    }
  });
})();
