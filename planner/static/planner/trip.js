(() => {
  const { el, icon, decode, post, openMap, unfold, showMap } = window.RQ;
  const $ = (id) => document.getElementById(id);
  const days = $("days"), status = $("status");
  let data = JSON.parse($("trip-data").textContent);
  const mapReady = openMap($("map"));
  const line = decode(data.line);
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  let pins = new Map();

  // The drawn landscape stands in for a photo that does not load.
  const photo = document.querySelector(".arrival img");
  const swap = () => photo.closest(".arrival").replaceWith($("no-photo").content);
  if (photo?.complete && !photo.naturalWidth) swap();
  else photo?.addEventListener("error", swap, { once: true });

  async function draw(move) {
    const map = await mapReady;
    if (!map) return;
    map.road(line);
    map.clear();
    data.stops.forEach((stop, i) => map.pin(i === 0 ? el("div", { class: "pin first" }) : el("div", { class: "pin town" }, String(i)), stop.lon, stop.lat, stop.name));
    pins = new Map();
    for (const pin of data.pins) {
      const face = pin.photo ? el("img", { src: pin.photo, alt: "", referrerPolicy: "no-referrer" }) : icon(pin.icon);
      const node = el("button", { type: "button", class: `pin ${pin.photo ? "shot" : pin.kind}`, onclick: () => reveal(pin.id) }, face);
      pins.set(`place-${pin.id}`, node);
      map.pin(node, pin.lon, pin.lat, `${pin.name}, day ${pin.day}`);
    }
    if (move) map.fit(line);
  }

  const unmark = () => days.querySelector(".picked")?.classList.remove("picked");

  // From the map to the plan: the place stays marked until a click anywhere else.
  function reveal(id) {
    const item = $(`place-${id}`);
    if (!item) return;
    unfold();
    unmark();
    item.classList.add("picked");
    item.scrollIntoView({ block: "center", behavior: calm.matches ? "auto" : "smooth" });
  }

  // iPhones send no click to the document for plain text or the map, so each part of the page listens.
  for (const part of document.body.children) {
    part.addEventListener("click", (event) => { if (!event.target.closest("button.pin, .picked")) unmark(); });
  }

  // From the plan to the map: pointing at a place lights up its pin.
  function light(event) {
    const id = event.target.closest?.("li[id]")?.id;
    for (const [key, pin] of pins) pin.classList.toggle("on", key === id);
  }
  days.addEventListener("mouseover", light);
  days.addEventListener("focusin", light);
  days.addEventListener("mouseleave", light);

  async function zoomTo(number) {
    const map = await mapReady;
    const day = data.days.find((entry) => entry.n === Number(number));
    // A day without a drive has no line of its own, so show what there is to see.
    const spots = day ? day.line.map(([lat, lon]) => [lon, lat]) : data.pins.filter((pin) => pin.day === Number(number)).map((pin) => [pin.lon, pin.lat]);
    map?.fit(spots);
  }

  // The tabs follow the day at the top of the panel.
  const tabs = $("day-tabs"), seen = new Set();
  const watcher = tabs && new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) seen[isIntersecting ? "add" : "delete"](Number(target.dataset.day));
    if (!seen.size) return;
    const now = String(Math.min(...seen));
    for (const tab of tabs.children) {
      if (tab.dataset.tab !== now) tab.removeAttribute("aria-current");
      else if (!tab.hasAttribute("aria-current")) {
        tab.setAttribute("aria-current", "true");
        tabs.scrollLeft = tab.offsetLeft - tabs.clientWidth / 2 + tab.offsetWidth / 2;
      }
    }
  }, { rootMargin: "-150px 0px -50% 0px" });
  function watch() {
    if (!watcher) return;
    watcher.disconnect();
    seen.clear();
    days.querySelectorAll(".day").forEach((day) => watcher.observe(day));
  }
  tabs?.addEventListener("click", (event) => { if (event.target.dataset.tab) zoomTo(event.target.dataset.tab); });
  watch();

  const DONE = { remove: "Removed", add: "Added", stay: "Place to stay changed" };
  days.addEventListener("click", async (event) => {
    const show = event.target.closest("[data-show]");
    if (show) {
      showMap();
      return zoomTo(show.dataset.show);
    }
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const { action, day, place } = button.dataset;
    days.querySelectorAll("[data-action]").forEach((other) => { other.disabled = true; });
    const open = new Set([...days.querySelectorAll("details[open]")].map((entry) => entry.dataset.keep));
    try {
      const reply = await post(days.dataset.edit, { action, day, place });
      days.innerHTML = reply.html; // rendered and escaped by our own server
      days.querySelectorAll("details").forEach((entry) => { entry.open = open.has(entry.dataset.keep); });
      data = reply.data;
      watch();
      status.textContent = `${DONE[action]}. Times for day ${day} are updated.`;
      draw(false);
      const target = action === "remove" ? $(`day-${day}`).querySelector("h2") : $(`place-${place}`);
      if (target) { target.tabIndex = -1; target.focus({ preventScroll: action === "remove" }); }
    } catch (error) {
      status.textContent = error.message;
      days.querySelectorAll("[data-action]").forEach((other) => { other.disabled = false; });
      status.scrollIntoView({ block: "nearest" });
    }
  });

  $("copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(location.href); status.textContent = "Link copied. Anyone with it can see this trip."; }
    catch { status.textContent = `Copy this link: ${location.href}`; }
  });
  $("print").addEventListener("click", () => print());

  // Deleting asks first. The red button in the box belongs to the same form, so it is the one that really sends it.
  const sure = $("sure");
  $("delete")?.addEventListener("submit", (event) => {
    if (event.submitter && sure.contains(event.submitter)) return;
    event.preventDefault();
    sure.showModal();
  });
  // A click on the dark area around the box lands on the dialog itself.
  sure?.addEventListener("click", (event) => { if (event.target === sure || event.target.value === "keep") sure.close(); });

  draw(true);
})();
