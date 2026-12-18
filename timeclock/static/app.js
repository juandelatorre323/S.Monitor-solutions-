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
  // Menu sections: opening one closes the others; a click elsewhere or Escape closes them.
  const sections = [...document.querySelectorAll(".topbar details.menu")];
  const closeMenus = (except) => sections.forEach((d) => { if (d !== except) d.open = false; });
  sections.forEach((d) => d.addEventListener("toggle", () => { if (d.open) closeMenus(d); }));
  document.addEventListener("click", (e) => { if (!e.target.closest(".topbar details.menu")) closeMenus(null); });
  document.addEventListener("keydown", (e) => {
    const open = e.key === "Escape" && sections.find((d) => d.open);
    if (open) { open.open = false; open.querySelector("summary").focus(); }
  });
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

// A search box beside every dropdown of people's names. Typing narrows the dropdown to the names
// that match (any part of the name, ignoring case and accents); Enter picks the first match.
// Options are removed and put back rather than hidden, because iPhones ignore hidden options.
(function () {
  const PEOPLE = 'select[name="employee_id"], select[name="employee"], select[name="emp"], ' +
                 'select[name="verifier_id"], select[data-name-search]';
  const fold = (s) => s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

  function enhance(select) {
    if (select.dataset.nameSearchReady || select.closest(".name-pick")) return;
    select.dataset.nameSearchReady = "1";
    const all = [...select.options];                 // every option, in the original order
    const input = document.createElement("input");
    input.type = "search";
    input.className = "name-search";
    input.placeholder = "Search names…";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "Search the names in this list");
    if (select.disabled) input.disabled = true;
    const wrap = document.createElement("span");
    wrap.className = "name-pick";
    select.before(wrap);
    wrap.append(input, select);

    input.addEventListener("input", () => {
      const q = fold(input.value.trim());
      const chosen = select.value;
      // Keep blank "Choose…/All" options; show the names that match.
      const keep = all.filter((o) => !q || o.value === "" || fold(o.textContent).includes(q));
      select.replaceChildren(...keep);
      if (keep.some((o) => o.value === chosen)) select.value = chosen;
      else {
        const first = keep.find((o) => o.value !== "");
        select.value = first ? first.value : (keep[0] ? keep[0].value : "");
      }
    });
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();                           // don't submit the form from the search box
      const first = [...select.options].find((o) => o.value !== "");
      if (first) {
        select.value = first.value;
        select.dispatchEvent(new Event("change", { bubbles: true }));   // e.g. lists that load on change
      }
    });
    // Clearing the search puts every name back, keeping the choice.
    input.addEventListener("search", () => { if (!input.value) input.dispatchEvent(new Event("input")); });
  }

  function run(root) { root.querySelectorAll(PEOPLE).forEach(enhance); }
  run(document);
  document.addEventListener("live:updated", () => run(document));
  window.nameSearch = run;                          // for parts of pages added later
})();

// Inline editing (_inline.html): an Edit button opens or closes its item's form in the row under it.
// A link to #<form id> (e.g. after a mistake on a full-page form) opens it too.
(function () {
  function open(d) {
    d.open = true;
    const f = d.querySelector("input:not([type=hidden]), select, textarea");
    if (f) f.focus({ preventScroll: true });
    d.closest("tr")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-edit]");
    if (!b) return;
    const d = document.getElementById(b.dataset.edit);
    if (!d) return;
    e.preventDefault();
    if (d.open) d.open = false; else open(d);
  });
  // Editors too big to put in every row (an employee's Edit page) load the first time they open.
  // `live`: reloading after a live update, not because someone opened it. That mustn't count as activity
  // (the session would never time out) or take the keyboard focus.
  async function load(d, live) {
    const box = d.querySelector(".inline-load[data-load]");
    if (!box || box.dataset.loaded) return;
    box.dataset.loaded = "1";
    try {
      const res = await fetch(box.dataset.load, { credentials: "same-origin", cache: "no-store",
                                                  headers: live ? { "X-Live-Refresh": "1" } : {} });
      if (res.redirected || !res.ok) { if (res.redirected) location.reload(); else throw new Error(res.status); return; }
      box.innerHTML = await res.text();
      for (const old of box.querySelectorAll("script")) {      // run its scripts (innerHTML doesn't)
        const s = document.createElement("script");
        s.textContent = old.textContent;
        old.replaceWith(s);
      }
      stackTables(box);
      if (window.nameSearch) window.nameSearch(box);
      const f = box.querySelector("input:not([type=hidden]), select, textarea");
      if (f && d.open && !live) f.focus({ preventScroll: true });
    } catch (e) {
      delete box.dataset.loaded;
      box.innerHTML = '<p class="bad">Couldn\'t load this. Close it and try again, or open it as a full page.</p>';
    }
  }
  document.addEventListener("toggle", (e) => {
    if (e.target.matches && e.target.matches("details.inline-edit") && e.target.open) load(e.target);
  }, true);
  // Live updates redraw the page: reload editors that are still open. This runs before the redraw's own
  // "toggle" events, which then find the editor already loading.
  document.addEventListener("live:updated", () => {
    document.querySelectorAll("details.inline-edit[open]").forEach((d) => load(d, true));
  });

  const fromHash = () => {
    const d = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (d && d.matches("details.inline-edit")) open(d);
  };
  fromHash();
  window.addEventListener("hashchange", fromHash);
})();
