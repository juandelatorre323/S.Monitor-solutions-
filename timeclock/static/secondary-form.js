// Secondary Log "Add an entry" forms: tick one or more types; each ticked type's result boxes
// are enabled, and within one type ticking one result unticks the other.
(function () {
  for (const box of document.querySelectorAll(".secondary-types")) {
    const form = box.closest("form");
    const sync = () => {
      for (const row of box.querySelectorAll(".type-row")) {
        const on = row.querySelector('input[name="kind"]').checked;
        row.classList.toggle("off", !on);
        for (const b of row.querySelectorAll(".result-opts input")) { b.disabled = !on; if (!on) b.checked = false; }
      }
    };
    box.addEventListener("change", (e) => {
      const t = e.target;
      if (t.name === "kind") return sync();
      if (t.checked) for (const b of t.closest(".result-opts").querySelectorAll("input"))
        if (b !== t) b.checked = false;
    });
    form.addEventListener("submit", (e) => {
      if (!box.querySelector('input[name="kind"]:checked')) {
        e.preventDefault();
        alert("Tick at least one type.");
      }
    });
    sync();
  }
})();
