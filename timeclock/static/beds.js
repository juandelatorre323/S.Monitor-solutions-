// Bed board: drag a resident onto a bed, or tap the resident and then the bed (touch screens and
// keyboards). The listeners are on the document, so they keep working when live updates redraw the page.
(function () {
  if (window.bedBoard) return;
  window.bedBoard = true;

  let picked = null;      // the resident being moved (their id)
  let sending = false;

  const board = () => document.getElementById("bed-board");
  const personAt = (el) => el.closest && el.closest("#bed-board .bed-person");
  const placeAt = (el) => el.closest && el.closest("#bed-board [data-place]");

  function pick(id) {
    picked = id;
    const b = board();
    if (!b) return;
    b.classList.toggle("picking", !!id);
    for (const p of b.querySelectorAll(".bed-person")) {
      const on = p.dataset.emp === id;
      p.classList.toggle("picked", on);
      p.setAttribute("aria-pressed", on ? "true" : "false");
    }
    const hint = document.getElementById("bed-hint");
    const el = id && b.querySelector('.bed-person[data-emp="' + id + '"]');
    if (hint) hint.textContent = el ? "Moving " + el.dataset.name + ". Tap a bed, or tap No Bed Assigned." : hint.dataset.text;
  }

  function say(lines, ask) {
    const d = document.getElementById("bed-dialog");
    d.querySelector(".bed-messages").replaceChildren(...lines.map((t) => {
      const p = document.createElement("p"); p.textContent = t; return p;
    }));
    d.querySelector("[value=yes]").hidden = !ask;
    d.querySelector("[value=no]").textContent = ask ? "Cancel" : "OK";
    d.returnValue = "no";
    d.showModal();
    return new Promise((done) => d.addEventListener("close", () => done(d.returnValue === "yes"), { once: true }));
  }

  async function send(emp, place, confirmed) {
    const form = new URLSearchParams({ csrf: board().dataset.csrf, employee_id: emp, bed_id: place.bed, expect: place.expect });
    if (confirmed) form.set("confirm", "1");
    const res = await fetch(board().dataset.url, { method: "POST", body: form, credentials: "same-origin",
                                                   redirect: "manual", headers: { Accept: "application/json" } });
    if (res.type === "opaqueredirect") { location.reload(); return; }       // signed out
    const r = await res.json().catch(() => ({ error: "That didn't work. Reload the page and try again." }));
    if (r.confirm) {
      if (await say(r.confirm, true)) return send(emp, place, true);
      return;
    }
    if (r.error) await say([r.error], false);
    location.reload();
  }

  async function move(emp, el) {
    if (sending || !emp) return;
    sending = true;
    const place = { bed: el.dataset.bed || "", expect: el.dataset.occupant || "" };
    pick(null);
    try { await send(emp, place, false); }
    catch (e) { await say(["No connection to the server. Nothing was changed."], false); }
    finally { sending = false; }
  }

  function tap(e) {
    const person = personAt(e.target), place = placeAt(e.target);
    if (!place) return false;
    if (!picked) {
      if (!person) return false;
      pick(person.dataset.emp);
    } else if (person && person.dataset.emp === picked) pick(null);
    else move(picked, place);
    return true;
  }
  document.addEventListener("click", tap);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && picked) pick(null);
    else if ((e.key === "Enter" || e.key === " ") && e.target.matches("#bed-board .bed-person, #bed-board [data-place]")) {
      if (tap(e)) e.preventDefault();
    }
  });

  function unmark() { for (const x of document.querySelectorAll("#bed-board .over")) x.classList.remove("over"); }
  document.addEventListener("dragstart", (e) => {
    const p = personAt(e.target);
    if (!p) return;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", p.dataset.name);
    // After the browser has taken its picture of what's being dragged.
    setTimeout(() => pick(p.dataset.emp), 0);
  });
  document.addEventListener("dragover", (e) => {
    const place = picked && placeAt(e.target);
    if (!place || place.hasAttribute("data-closed")) { unmark(); return; }
    e.preventDefault();
    if (!place.classList.contains("over")) { unmark(); place.classList.add("over"); }
  });
  document.addEventListener("drop", (e) => {
    const place = picked && placeAt(e.target);
    if (!place) return;
    e.preventDefault();
    unmark();
    move(picked, place);
  });
  document.addEventListener("dragend", () => { unmark(); pick(null); });
  document.addEventListener("live:updated", () => { if (picked) pick(picked); });
})();
