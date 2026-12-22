(() => {
  const { el, icon, decode, post, openMap } = window.RQ;
  const $ = (id) => document.getElementById(id);
  const days = $("days"), status = $("status");
  let data = JSON.parse($("trip-data").textContent);
  const mapReady = openMap($("map"));
  const line = decode(data.line);

  async function draw(move) {
    const map = await mapReady;
    if (!map) return;
    map.road(line);
    map.clear();
    data.stops.forEach((stop, i) => map.pin(i === 0 ? el("div", { class: "pin first" }) : el("div", { class: "pin town" }, String(i)), stop.lon, stop.lat, stop.name));
    for (const pin of data.pins) {
      const node = el("button", { type: "button", class: `pin ${pin.kind}`, onclick: () => reveal(pin.id) }, icon(pin.icon));
      map.pin(node, pin.lon, pin.lat, `${pin.name}, day ${pin.day}`);
    }
    if (move) map.fit(line);
  }

  function reveal(id) {
    const item = $(`place-${id}`);
    if (!item) return;
    item.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    item.classList.remove("flash");
    requestAnimationFrame(() => item.classList.add("flash"));
  }

  const DONE = { remove: "Removed", add: "Added", stay: "Place to stay changed" };
  days.addEventListener("click", async (event) => {
    const show = event.target.closest("[data-show]");
    if (show) {
      const map = await mapReady;
      const day = data.days.find((entry) => entry.n === Number(show.dataset.show));
      if (map && day) map.fit(day.line.map(([lat, lon]) => [lon, lat]));
      return;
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
  $("delete")?.addEventListener("submit", (event) => { if (!confirm("Delete this trip? This cannot be undone.")) event.preventDefault(); });
  draw(true);
})();
