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

// "Searched By" shows (and is required) when a type that needs it is ticked, e.g. Vehicle Search;
// "Where was the contraband put?" shows (and is required) when any Contraband Found box is ticked.
(function () {
  for (const form of document.querySelectorAll("form.secondary-form")) {
    const searched = form.querySelector(".searched-by");
    const stored = form.querySelector(".contraband-stored");
    const needs = (searched && searched.dataset.for || "").split(" ").filter(Boolean);
    const sync = () => {
      const kinds = [...form.querySelectorAll('input[name="kind"]:checked')].map((b) => b.value);
      if (searched) searched.hidden = !kinds.some((k) => needs.includes(k));
      if (stored) {
        const found = [...form.querySelectorAll('.result-opts input:checked')].some((b) => b.closest("label").classList.contains("pos"));
        stored.hidden = !found;
        stored.querySelector("input").required = found;
      }
    };
    form.addEventListener("change", sync);
    form.addEventListener("submit", (e) => {
      if (searched && !searched.hidden && !searched.querySelector("input:checked")) {
        e.preventDefault();
        alert("Tick the staff who searched the vehicle.");
      }
    });
    sync();
  }
})();
