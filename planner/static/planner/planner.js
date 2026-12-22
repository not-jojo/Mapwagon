(() => {
  const { el, icon, decode, post, openMap } = window.RQ;
  const $ = (id) => document.getElementById(id);
  const form = $("plan"), list = $("stops"), results = $("results"), busy = $("busy");
  const KEY = "roadquest-plan";
  const MAX = 12;
  const mapReady = openMap($("map"));
  let stops = [{ name: "" }, { name: "", nights: 0 }];
  let found = null;
  let serial = 0;

  // --- Stops ---------------------------------------------------------------

  function drawStops(focus) {
    list.replaceChildren(...stops.map(stopRow));
    $("add-stop").hidden = stops.length >= MAX;
    $("best-order-row").hidden = stops.length < 4;
    $("example").hidden = stops.some((stop) => stop.name);
    if (focus !== undefined) list.querySelectorAll("input")[focus]?.focus();
    drawPreview();
  }

  function stopRow(stop, index) {
    const last = index === stops.length - 1;
    const label = index === 0 ? "Starting from" : last ? "Destination" : `Stop ${index}`;
    const input = el("input", { type: "text", "aria-label": label, placeholder: label, autocomplete: "off", spellcheck: "false", maxlength: 80, role: "combobox", "aria-expanded": "false", "aria-autocomplete": "list" });
    input.value = stop.region && stop.name !== stop.region ? `${stop.name}, ${stop.region}` : stop.name;
    const name = el("div", { class: "name" }, input);
    suggest(input, name, stop, index);
    const row = el("div", { class: "stop-row" }, name);
    if (index > 0) {
      const nights = el("select", { "aria-label": `Nights in ${stop.name || label.toLowerCase()}` });
      for (let n = 0; n <= 14; n++) nights.append(el("option", { value: n }, n === 0 ? (last ? "End here" : "Pass by") : n === 1 ? "1 night" : `${n} nights`));
      nights.value = stop.nights || 0;
      nights.addEventListener("change", () => { stop.nights = Number(nights.value); save(); });
      row.append(nights);
    }
    if (index > 1) row.append(el("button", { type: "button", class: "icon", "aria-label": `Move ${stop.name || label.toLowerCase()} earlier`, title: "Move earlier", onclick: () => { [stops[index - 1], stops[index]] = [stops[index], stops[index - 1]]; drawStops(index - 1); save(); } }, icon("up")));
    if (stops.length > 2) row.append(el("button", { type: "button", class: "icon", "aria-label": `Remove ${stop.name || label.toLowerCase()}`, title: "Remove", onclick: () => { stops.splice(index, 1); stops[0].nights = 0; drawStops(Math.max(0, index - 1)); save(); } }, icon("close")));
    return el("li", {}, index === 0 ? el("span", { class: "dot" }) : el("span", { class: "sign", "aria-hidden": "true" }, String(index)), row);
  }

  function suggest(input, box, stop, index) {
    const id = `suggest-${++serial}`;
    let menu = null, places = [], active = -1, timer = 0, asked = 0;
    const close = () => { menu?.remove(); menu = null; active = -1; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
    const mark = (to) => {
      active = (to + places.length) % places.length;
      [...menu.children].forEach((item, i) => item.setAttribute("aria-selected", i === active));
      input.setAttribute("aria-activedescendant", `${id}-${active}`);
    };
    const choose = (place) => {
      Object.assign(stop, { name: place.name, region: place.region, lat: place.lat, lon: place.lon });
      close();
      const next = stops.findIndex((other, i) => i > index && !other.name);
      drawStops(next === -1 ? undefined : next);
      save();
    };
    input.addEventListener("input", () => {
      stop.name = input.value.trim();
      delete stop.lat; delete stop.lon; delete stop.region;
      input.removeAttribute("aria-invalid");
      $("example").hidden = stops.some((other) => other.name);
      clearTimeout(timer);
      save();
      if (stop.name.length < 2) return close();
      timer = setTimeout(async () => {
        const turn = ++asked;
        try {
          const reply = await fetch(`/api/places/?q=${encodeURIComponent(stop.name.toLowerCase())}`);
          const data = await reply.json();
          if (turn !== asked || document.activeElement !== input) return;
          places = data.places || [];
        } catch { places = []; }
        close();
        if (!places.length) return;
        menu = el("ul", { class: "suggest", role: "listbox", id, "aria-label": "Suggestions" }, ...places.map((place, i) =>
          el("li", { role: "option", id: `${id}-${i}`, "aria-selected": "false", onmousedown: (event) => { event.preventDefault(); choose(place); } }, place.name, el("small", {}, place.detail))));
        input.setAttribute("aria-controls", id);
        input.setAttribute("aria-expanded", "true");
        box.append(menu);
      }, 220);
    });
    input.addEventListener("keydown", (event) => {
      if (!menu) return;
      if (event.key === "ArrowDown") { event.preventDefault(); mark(active + 1); }
      else if (event.key === "ArrowUp") { event.preventDefault(); mark(active === -1 ? places.length - 1 : active - 1); }
      else if (event.key === "Enter") { event.preventDefault(); choose(places[Math.max(0, active)]); }
      else if (event.key === "Escape") close();
    });
    input.addEventListener("blur", () => { asked++; clearTimeout(timer); close(); });
  }

  $("add-stop").addEventListener("click", () => { stops.splice(stops.length - 1, 0, { name: "", nights: 0 }); drawStops(stops.length - 2); save(); });
  $("example").addEventListener("click", () => {
    stops = [
      { name: "Vancouver", region: "BC", lat: 49.2609, lon: -123.114 },
      { name: "Banff", region: "AB", lat: 51.1784, lon: -115.5708, nights: 2 },
      { name: "Calgary", region: "AB", lat: 51.0456, lon: -114.0575, nights: 0 },
    ];
    drawStops();
    save();
  });

  // --- Filters -------------------------------------------------------------

  const field = (name) => form.elements[name];
  const ticked = (name) => [...form.querySelectorAll(`[name=${name}]:checked`)].map((input) => input.value);
  const miles = () => field("units").value === "mi";
  const length = (km) => (miles() ? `${Math.round(km / 1.609344)} mi` : `${Math.round(km)} km`);
  const hours = (value) => `${Math.floor(value)}${value % 1 ? "½" : ""} hour${value > 1 ? "s" : ""}`;

  function describe() {
    const chosen = field("detour_km").value || "15";
    field("detour_km").replaceChildren(...[5, 15, 30].map((km) => el("option", { value: km }, `Up to ${length(km)}`)));
    field("detour_km").value = chosen;
    const drive = Number(field("hours").value), pace = Number(field("pace").value), electric = field("vehicle").value === "ev";
    form.querySelector("[data-for=hours]").textContent = hours(drive);
    form.querySelector("[data-for=pace]").textContent = pace || "None";
    form.querySelector("[data-for=range_km]").textContent = length(field("range_km").value);
    $("range-label").textContent = electric ? "Range on a full charge" : "Range on a full tank";
    form.querySelector("[data-summary=pace]").textContent = `${hours(drive)} of driving, ${pace || "no"} sight${pace === 1 ? "" : "s"} a day`;
    const beds = [...form.querySelectorAll("[name=stay]:checked")].map((input) => input.dataset.short.replace("inns and b&bs", "inns"));
    form.querySelector("[data-summary=stay]").textContent = beds.join(", ") || "Nothing chosen";
    const avoid = ticked("avoid");
    form.querySelector("[data-summary=vehicle]").textContent = `${electric ? "Electric" : "Gas"}, ${length(field("range_km").value)}${avoid.length ? `, no ${avoid.join(" or ")}` : ""}`;
  }

  const prefs = () => ({
    start_date: field("start_date").value, depart: field("depart").value, hours: field("hours").value, pace: field("pace").value,
    priority: field("priority").value, detour_km: field("detour_km").value, units: field("units").value, vehicle: field("vehicle").value,
    range_km: field("range_km").value, interests: ticked("interests"), stay: ticked("stay"), avoid: ticked("avoid"),
  });

  function save() {
    try { localStorage.setItem(KEY, JSON.stringify({ stops, prefs: prefs() })); } catch { /* private window */ }
  }

  const iso = (date) => new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  function restore() {
    const today = new Date();
    field("start_date").min = iso(today);
    field("start_date").value = iso(new Date(today.getTime() + 7 * 864e5));
    if (["en-US"].includes(navigator.language)) field("units").value = "mi";
    try {
      const saved = JSON.parse(localStorage.getItem(KEY));
      if (saved?.stops?.length >= 2) stops = saved.stops;
      for (const [name, value] of Object.entries(saved?.prefs || {})) {
        if (Array.isArray(value)) form.querySelectorAll(`[name=${name}]`).forEach((input) => { input.checked = value.includes(input.value); });
        else if (name === "detour_km") { describe(); field(name).value = value; }
        else if (name !== "start_date" || value >= iso(today)) field(name).value = value;
      }
    } catch { /* nothing saved */ }
  }
  form.addEventListener("input", (event) => { if (event.target.name) { describe(); save(); } });

  // --- Finding routes ------------------------------------------------------

  function working(text) {
    busy.hidden = !text;
    $("busy-text").textContent = text || "";
    form.querySelector("[type=submit]").disabled = $("build").disabled = Boolean(text);
  }
  function fail(id, message) {
    $(id).textContent = message;
    $(id).hidden = !message;
    if (message) $(id).scrollIntoView({ block: "nearest" });
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    fail("plan-error", "");
    const empty = stops.findIndex((stop, i) => !stop.name && (i === 0 || i === stops.length - 1));
    if (empty !== -1) {
      const input = list.querySelectorAll("input")[empty];
      input.setAttribute("aria-invalid", "true");
      input.focus();
      return fail("plan-error", empty === 0 ? "Add where you are starting from." : "Add a destination.");
    }
    working("Comparing roads. Long trips can take half a minute.");
    try {
      found = await post("/api/routes/", { stops, prefs: prefs(), best_order: $("best-order").checked && stops.length > 3 });
      showResults();
    } catch (error) {
      fail("plan-error", error.message);
    }
    working("");
  });

  function showResults() {
    const names = found.stops.map((stop) => stop.name);
    $("results-title").textContent = `${names[0]} to ${names.at(-1)}`;
    $("notes").replaceChildren(...(found.notes.length ? [el("ul", { class: "notes" }, ...found.notes.map((note) => el("li", {}, note)))] : []));
    $("options").replaceChildren(...found.options.map((option, index) => {
      const facts = [length(option.distance_m / 1000)];
      if (option.highway >= 0.05) facts.push(`${Math.round(option.highway * 100)}% highway`);
      if (ticked("interests").length) facts.push(`${option.sights} sight${option.sights === 1 ? "" : "s"} nearby`);
      if (option.gap_m) facts.push(`${length(option.gap_m / 1000)} without ${field("vehicle").value === "ev" ? "a fast charger" : "gas"}, more than your range`);
      if (option.toll) facts.push("has tolls");
      if (option.ferry) facts.push("has a ferry");
      const past = option.via.length && !option.recommended ? `Goes past ${option.via.map((via) => via.name).join(", ")}.` : "";
      return el("label", { class: "option" },
        el("input", { type: "radio", name: "option", value: option.key, checked: index === 0, onchange: () => drawRoutes(option.key, false) }),
        el("span", { class: "head" }, el("strong", {}, option.name), el("span", { class: "time" }, duration(option.duration_s))),
        option.recommended ? el("span", { class: "best" }, "Best match") : null,
        el("p", {}, option.reason || past),
        el("p", { class: "meta" }, facts.join(", ")));
    }));
    form.hidden = true;
    results.hidden = false;
    fail("build-error", "");
    $("results-title").focus();
    drawRoutes(found.options[0].key, true);
  }

  const duration = (seconds) => {
    const minutes = Math.round(seconds / 60);
    return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60 ? `${minutes % 60} min` : ""}`.trim();
  };

  $("back").addEventListener("click", () => { results.hidden = true; form.hidden = false; found = null; drawPreview(); form.querySelector("input").focus(); });

  $("build").addEventListener("click", async () => {
    fail("build-error", "");
    working("Planning each day.");
    try {
      const option = document.querySelector("[name=option]:checked").value;
      location.href = (await post("/api/trips/", { token: found.token, option })).url;
    } catch (error) {
      working("");
      fail("build-error", error.message);
    }
  });
  addEventListener("pageshow", (event) => { if (event.persisted) working(""); });

  // --- Map -----------------------------------------------------------------

  function placePins(map, places) {
    map.clear();
    places.forEach((stop, i) => map.pin(i === 0 ? el("div", { class: "pin first" }) : el("div", { class: "pin town" }, String(i)), stop.lon, stop.lat, stop.name));
  }
  async function drawPreview() {
    const map = await mapReady;
    if (!map || found) return;
    const placed = stops.filter((stop) => stop.lat !== undefined);
    map.road(null);
    placePins(map, placed);
    if (placed.length) map.fit(placed.map((stop) => [stop.lon, stop.lat]), 9);
  }
  async function drawRoutes(key, move) {
    const map = await mapReady;
    if (!map || !found) return;
    const lines = Object.fromEntries(found.options.map((option) => [option.key, decode(option.line)]));
    map.road(lines[key], Object.entries(lines).filter(([other]) => other !== key).map(([, points]) => points));
    placePins(map, found.stops);
    for (const via of found.options.find((option) => option.key === key).via) map.pin(el("div", { class: "pin sight" }, icon("landmarks")), via.lon, via.lat, via.name);
    if (move) map.fit(Object.values(lines).flat());
  }

  restore();
  describe();
  drawStops();
})();
