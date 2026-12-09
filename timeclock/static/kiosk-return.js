// Back to the kiosk after idle time.
// Opening the kiosk marks this browser tab as a kiosk tab. When someone in that tab goes on to
// another page (Staff Sign In, Admin, Staff Log...) and leaves it, the page goes back to the kiosk
// after KIOSK_IDLE_SECONDS with nobody touching it, so the kiosk is ready for the next scan.
// A countdown shows for the last few seconds; any touch, key or scroll keeps the page open.
// Other tabs and computers aren't affected. Pages shown inside the kiosk (the check-in panel) skip it.
(function () {
  if (window.top !== window) return;
  const body = document.body;
  const seconds = Number(body.dataset.kioskIdle) || 0;
  const KEY = "kioskHome";
  if (body.classList.contains("kiosk")) {
    try { sessionStorage.setItem(KEY, location.pathname); } catch (e) { /* private mode */ }
    return;
  }
  let home = null;
  try { home = sessionStorage.getItem(KEY); } catch (e) { /* private mode */ }
  if (!home || !seconds) return;

  const warnFor = Math.min(15, Math.max(5, Math.floor(seconds / 4)));
  let last = Date.now(), notice = null;
  const keep = () => {
    last = Date.now();
    if (notice) { notice.remove(); notice = null; }
  };
  for (const ev of ["pointerdown", "keydown", "wheel", "touchstart", "input", "scroll"]) {
    window.addEventListener(ev, keep, { passive: true, capture: true });
  }
  setInterval(() => {
    const left = seconds - (Date.now() - last) / 1000;
    if (left <= 0) { location.assign(home); return; }
    if (left <= warnFor) {
      if (!notice) {
        notice = document.createElement("button");
        notice.type = "button";
        notice.className = "idle-return no-print";
        notice.setAttribute("aria-live", "polite");
        body.append(notice);
      }
      notice.textContent = `Returning to the kiosk in ${Math.ceil(left)} s · Tap to stay`;
    }
  }, 1000);
})();
