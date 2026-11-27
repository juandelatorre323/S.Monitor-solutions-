// Saves BA/UA check boxes as soon as they change. Positive and Negative for the
// same test are mutually exclusive; unticking both means "not tested".
(function () {
  function fmt(ts) {
    const d = new Date(ts), p = (n) => String(n).padStart(2, "0");
    const day = d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "2-digit", year: "numeric" });
    return `${day}  ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  document.addEventListener("change", async (e) => {
    const box = e.target;
    if (!box.matches(".tests-cell input[type=checkbox]")) return;
    const form = box.form;
    if (box.checked) {
      for (const other of form.elements) {
        if (other !== box && other.name === box.name) other.checked = false;
      }
    }
    const cell = box.closest("td");
    cell.classList.toggle("positive",
      [...form.elements].some((x) => x.name === box.name && x.value === "POS" && x.checked));

    const data = new FormData(form);
    for (const key of ["ba", "ua"]) if (!data.has(key)) data.set(key, "");
    const meta = document.getElementById("tests-meta-" + form.id.replace("tests-", ""));
    try {
      const res = await fetch(form.action, { method: "POST", body: data, headers: { "X-Requested-With": "fetch" } });
      const r = await res.json();
      if (!res.ok || !r.ok) throw new Error(r.message || "Save failed");
      meta.innerHTML = "";
      meta.append(r.by, document.createElement("br"));
      const s = document.createElement("small"); s.textContent = fmt(r.at) + " · saved"; meta.append(s);
    } catch (err) {
      meta.textContent = "Not saved: " + err.message + ". Reload and try again.";
      meta.classList.add("bad");
    }
  });
})();
