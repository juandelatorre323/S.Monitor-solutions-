// Small enhancements for phones, and live updates, shared by every page.

// Stacked tables: on narrow screens each row becomes a card, and each cell needs its column
// name. Copy the header text into data-label so CSS can show it.
function stackTables(root) {
  root.querySelectorAll("table").forEach((table) => {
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
}

// Alert bar: on phones, fold the non-urgent alerts behind one button. The choice to show them
// lasts for this browser tab, so it doesn't fold again on every page.
function setUpAlertBar() {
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
}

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
  stackTables(document);
  setUpAlertBar();
})();

// Live updates. The server keeps change counters that move whenever any log gets a new,
// changed or voided entry (database triggers, see db.py). Every few seconds this asks for them;
// when one this page shows has moved, it fetches the page again and swaps in the new content,
// keeping the scroll position. If someone is part-way through a form, it waits and says so.
// The kiosk does its own refreshing (kiosk.js).
(function () {
  const body = document.body;
  const watch = (body.dataset.liveWatch || "").split(" ").filter(Boolean);
  if (!watch.length || !body.dataset.liveUrl || body.classList.contains("kiosk")) return;
  const POLL_MS = 3000;
  let seen = JSON.parse(body.dataset.liveVersion || "{}");
  let pending = false, busyForms = new WeakSet(), timer = null, notice = null, running = false;

  const moved = (v) => watch.some((k) => k in v && v[k] !== seen[k]);

  // Typing in a form (other than the instant-save BA/UA and result boxes) holds updates back.
  document.addEventListener("input", (e) => {
    const f = e.target.form;
    if (f && !e.target.closest(".tests-cell")) busyForms.add(f);
  }, true);
  document.addEventListener("change", (e) => {
    const f = e.target.form;
    if (f && !e.target.closest(".tests-cell")) busyForms.add(f);
  }, true);

  function busy() {
    const a = document.activeElement;
    if (a && a.matches("input:not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]), textarea, select")
        && a.closest("main")) return true;
    if ([...document.forms].some((f) => busyForms.has(f) && document.contains(f))) return true;
    if (window.getSelection && String(window.getSelection()).length) return true;
    return document.querySelector("dialog[open]") !== null;
  }

  function showNotice() {
    if (notice) return;
    notice = document.createElement("div");
    notice.className = "live-notice no-print";
    notice.setAttribute("role", "status");
    notice.innerHTML = "New entries are waiting. They'll appear when you finish here. ";
    const b = document.createElement("button");
    b.type = "button"; b.className = "small"; b.textContent = "Show now (discards what you typed)";
    b.addEventListener("click", () => refresh(true));
    notice.append(b);
    body.append(notice);
  }
  function hideNotice() { if (notice) { notice.remove(); notice = null; } }

  // <details> people opened or closed stay that way after a redraw (matched by their summary).
  function detailsKey(d, i) { const s = d.querySelector("summary"); return (s ? s.textContent.trim() : "") + "#" + i; }

  // Scripts inside the page run again on the new content. Ones that set themselves up on the
  // whole document (tests.js) guard against running twice.
  function rerunScripts(root) {
    for (const old of root.querySelectorAll("script")) {
      const s = document.createElement("script");
      for (const a of old.attributes) s.setAttribute(a.name, a.value);
      s.textContent = old.textContent;
      old.replaceWith(s);
    }
  }

  async function refresh(force) {
    if (running) return;
    if (!force && busy()) { pending = true; showNotice(); return; }
    running = true;
    try {
      const res = await fetch(location.href, { headers: { "X-Live-Refresh": "1", Accept: "text/html" },
                                               redirect: "manual", credentials: "same-origin", cache: "no-store" });
      // Signed out (timed out, or the account changed): show the sign-in page normally.
      if (res.type === "opaqueredirect" || res.status >= 300) { location.reload(); return; }
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const fresh = doc.querySelector("main"), main = document.querySelector("main");
      if (!fresh || !main) { location.reload(); return; }
      const open = new Map([...main.querySelectorAll("details")].map((d, i) => [detailsKey(d, i), d.open]));
      const x = window.scrollX, y = window.scrollY;
      main.className = fresh.className;
      main.replaceChildren(...[...fresh.childNodes].map((n) => document.adoptNode(n)));
      main.querySelectorAll("details").forEach((d, i) => {
        const k = detailsKey(d, i);
        if (open.has(k)) d.open = open.get(k);
      });
      // The alert bar above the page (counts due, overdue doses, unaccounted residents).
      const bar = document.getElementById("acct-bar"), newBar = doc.getElementById("acct-bar");
      if (newBar) {
        const adopted = document.adoptNode(newBar);
        if (bar) bar.replaceWith(adopted); else main.before(adopted);
        setUpAlertBar();
      } else if (bar) bar.remove();
      stackTables(main);
      rerunScripts(main);
      window.scrollTo(x, y);
      seen = JSON.parse(doc.body.dataset.liveVersion || "{}");
      busyForms = new WeakSet();
      pending = false;
      hideNotice();
      document.dispatchEvent(new CustomEvent("live:updated"));
    } catch (e) {
      // Offline or the server restarting: try again on the next poll.
    } finally {
      running = false;
    }
  }

  async function poll() {
    if (document.hidden) return;
    try {
      const res = await fetch(body.dataset.liveUrl, { cache: "no-store", credentials: "same-origin" });
      if (!res.ok) return;
      const v = await res.json();
      if (moved(v) || pending) await refresh(false);
    } catch (e) { /* try again next time */ }
  }

  timer = setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
})();
