// Small enhancements for phones, shared by every page except the kiosk.
(function () {
  // Menu button: on narrow screens the nav links collapse behind it.
  const toggle = document.querySelector(".menu-toggle");
  const bar = document.querySelector(".topbar");
  if (toggle && bar) {
    toggle.addEventListener("click", () => {
      const open = bar.classList.toggle("open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  // Stacked tables: on narrow screens each row becomes a card, and each cell needs its column
  // name. Copy the header text into data-label so CSS can show it.
  document.querySelectorAll("table").forEach((table) => {
    const head = [...table.rows].find((r) => r.cells.length && [...r.cells].every((c) => c.tagName === "TH"));
    if (!head) return;
    table.classList.add("stackable");
    head.classList.add("head-row");
    const labels = [];
    for (const th of head.cells) {
      for (let i = 0; i < (th.colSpan || 1); i++) labels.push(th.textContent.trim());
    }
    for (const row of table.rows) {
      if (row === head) continue;
      let col = 0;
      for (const cell of row.cells) {
        if (!cell.textContent.trim() && !cell.querySelector("input, select, button, img")) cell.classList.add("blank");
        if (cell.colSpan > 1) cell.classList.add("full");
        else if (labels[col]) cell.dataset.label = labels[col];
        col += cell.colSpan || 1;
      }
    }
  });
})();

// Alert bar: on phones, fold the non-urgent alerts behind one button. The choice to show them
// lasts for this browser tab, so it doesn't fold again on every page.
(function () {
  var bar = document.getElementById("acct-bar");
  if (!bar || !bar.classList.contains("foldable")) return;
  var button = bar.querySelector(".acct-toggle");
  var open = false;
  try { open = sessionStorage.getItem("acctBarOpen") === "1"; } catch (e) {}
  function apply() {
    bar.classList.toggle("folded", !open);
    button.setAttribute("aria-expanded", open ? "true" : "false");
    button.textContent = open ? "Show fewer ▴" : button.getAttribute("data-more");
  }
  button.addEventListener("click", function () {
    open = !open;
    try { sessionStorage.setItem("acctBarOpen", open ? "1" : "0"); } catch (e) {}
    apply();
  });
  apply();
})();
