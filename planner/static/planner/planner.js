(() => {
  const { el, icon, decode, post, openMap, suggest, sortable, units, unitsKnown, setUnits, unfold } = window.RQ;
  const $ = (id) => document.getElementById(id);
  const form = $("plan"), list = $("stops"), results = $("results"), setup = $("setup");
  // A saved trip that is being changed. Its half-finished changes stay apart from the next trip in the making.
  const editing = JSON.parse($("editing-trip")?.textContent || "null");
  const KEY = editing ? `mapwagon-edit-${editing.slug}-${editing.version}` : "mapwagon-plan";
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const MAX = 12;
  const mapReady = openMap($("map"));
  let stops = [{ name: "" }, { name: "", nights: 0 }];
  let found = null;

  // --- Stops ---------------------------------------------------------------

  let drawn = new Map(); // each stop and the row that shows it

  function drawStops(focus) {
    const before = new Map([...drawn].map(([stop, row]) => [stop, { top: row.getBoundingClientRect().top, held: row.classList.contains("held") }]));
    list.replaceChildren(...stops.map(stopRow));
    drawn = new Map(stops.map((stop, i) => [stop, list.children[i].querySelector(".stop-row")]));
    if (before.size && !calm.matches) glide(before);
    $("add-stop").hidden = stops.length >= MAX;
    $("best-order-row").hidden = stops.length < 4;
    $("drag-hint").hidden = stops.length < 3;
    showTools();
    if (focus !== undefined) list.querySelectorAll("input")[focus]?.focus();
    drawPreview();
  }

  function showTools() {
    const started = stops.length > 2 || stops.some((stop) => stop.name);
    $("clear").hidden = !started || Boolean(editing);
    $("ideas").hidden = started;
    if (started) $("cleared").replaceChildren();
  }

  // Every row slides from where it was to its new place, and a new one fades in.
  function glide(before) {
    for (const [stop, row] of drawn) {
      const old = before.get(stop), by = old && old.top - row.getBoundingClientRect().top;
      if (!old) row.animate([{ opacity: 0, transform: "translateY(-10px)" }, {}], { duration: 220, easing: "ease-out" });
      else if (old.held) {
        row.classList.add("landing");
        row.animate([{ transform: `translateY(${by}px)`, scale: 1.02, boxShadow: "0 10px 26px rgba(15, 61, 46, .3)" }, { boxShadow: "0 0 0 rgba(15, 61, 46, 0)" }], { duration: 200, easing: "ease-out" })
          .finished.finally(() => row.classList.remove("landing"));
      } else if (Math.abs(by) > 1) row.animate([{ transform: `translateY(${by}px)` }, {}], { duration: 220, easing: "cubic-bezier(.2, .8, .3, 1)" });
    }
  }

  const called = (stop, index) => stop.name || (index === 0 ? "the start" : index === stops.length - 1 ? "the destination" : `stop ${index}`);

  function move(from, to) {
    if (from !== to) {
      const [stop] = stops.splice(from, 1);
      stops.splice(to, 0, stop);
      $("best-order").checked = false; // the order is now chosen by hand
      $("order-said").textContent = `${stop.name || "The empty stop"} is now ${to === 0 ? "the start" : to === stops.length - 1 ? "the destination" : `stop ${to}`}.`;
    }
    drawStops();
    if (from !== to) save();
  }
  sortable(list, move);

  // The same without dragging: arrow keys on the handle, or a tap for two buttons.
  function openMoves(index, focus) {
    closeMoves();
    const grip = list.children[index].querySelector(".grip");
    const button = (name, text, to) => el("button", { type: "button", disabled: to < 0 || to >= stops.length, class: name, onclick: () => { move(index, to); openMoves(to, name); } }, icon("up"), text);
    const box = el("div", { class: "moves", role: "group", "aria-label": `Move ${called(stops[index], index)}` }, button("earlier", "Move up", index - 1), button("later", "Move down", index + 1));
    grip.after(box);
    grip.setAttribute("aria-expanded", "true");
    (box.querySelector(`.${focus}:enabled`) || box.querySelector("button:enabled")).focus();
  }
  function closeMoves() {
    const box = list.querySelector(".moves");
    if (!box) return false;
    box.parentElement.querySelector(".grip").setAttribute("aria-expanded", "false");
    box.remove();
    return true;
  }
  document.addEventListener("pointerdown", (event) => { if (!event.target.closest(".moves, .grip")) closeMoves(); });
  list.addEventListener("click", (event) => {
    const grip = event.target.closest(".grip");
    if (grip && !(grip.getAttribute("aria-expanded") === "true" && closeMoves())) openMoves([...list.children].indexOf(grip.closest("li")));
  });
  list.addEventListener("keydown", (event) => {
    const row = event.target.closest("li"), index = [...list.children].indexOf(row);
    if (event.key === "Escape" && closeMoves()) row.querySelector(".grip").focus();
    const by = { ArrowUp: -1, ArrowDown: 1 }[event.key];
    if (!by || !event.target.matches(".grip")) return;
    event.preventDefault();
    if (!stops[index + by]) return;
    move(index, index + by);
    list.children[index + by].querySelector(".grip").focus();
  });

  function stopRow(stop, index) {
    const last = index === stops.length - 1;
    const label = index === 0 ? "Starting from" : last ? "Destination" : `Stop ${index}`;
    const input = el("input", { type: "text", "aria-label": label, placeholder: label, autocomplete: "off", spellcheck: "false", maxlength: 80 });
    input.value = stop.region && stop.name !== stop.region ? `${stop.name}, ${stop.region}` : stop.name;
    const grip = el("button", { type: "button", class: "grip", title: "Drag to move", "aria-label": `Move ${called(stop, index)}`, "aria-expanded": "false", "aria-describedby": "drag-keys" }, icon("grip"));
    const name = el("div", { class: "name" }, grip, input);
    suggest(input, name, {
      typed: (text) => {
        stop.name = text;
        delete stop.lat; delete stop.lon; delete stop.region;
        showTools();
        save();
      },
      picked: (place) => {
        Object.assign(stop, { name: place.name, region: place.region, lat: place.lat, lon: place.lon });
        const next = stops.findIndex((other, i) => i > index && !other.name);
        drawStops(next === -1 ? undefined : next);
        save();
      },
    });
    const row = el("div", { class: "stop-row" }, name);
    if (index > 0) {
      const nights = el("select", { "aria-label": `Nights in ${stop.name || label.toLowerCase()}` });
      for (let n = 0; n <= 14; n++) nights.append(el("option", { value: n }, n === 0 ? (last ? "End here" : "Pass by") : n === 1 ? "1 night" : `${n} nights`));
      nights.value = stop.nights || 0;
      nights.addEventListener("change", () => { stop.nights = Number(nights.value); save(); });
      row.append(nights);
    }
    if (stops.length > 2) row.append(el("button", { type: "button", class: "icon", "aria-label": `Remove ${stop.name || label.toLowerCase()}`, title: "Remove", onclick: () => { stops.splice(index, 1); drawStops(Math.max(0, index - 1)); save(); } }, icon("close")));
    return el("li", {}, index === 0 ? el("span", { class: "dot" }) : el("span", { class: "sign", "aria-hidden": "true" }, String(index)), row);
  }

  $("add-stop").addEventListener("click", () => { stops.splice(stops.length - 1, 0, { name: "", nights: 0 }); drawStops(stops.length - 2); save(); });
  function clearRoute() {
    const before = { stops, best: $("best-order").checked };
    stops = [{ name: "" }, { name: "", nights: 0 }];
    $("best-order").checked = false;
    showForm();
    drawStops(0);
    save();
    $("cleared").replaceChildren("Route cleared. ", el("button", { type: "button", class: "link", onclick: () => {
      stops = before.stops;
      $("best-order").checked = before.best;
      drawStops(0);
      save();
    } }, "Undo"));
  }
  $("clear").addEventListener("click", clearRoute);
  $("clear-results").addEventListener("click", clearRoute);

  // --- Filters -------------------------------------------------------------

  const field = (name) => form.elements[name];
  // The vehicle settings sit above the form, so look at the whole page.
  const inputs = (name) => [...document.querySelectorAll(`input[name=${name}]`)];
  const ticked = (name) => inputs(name).filter((input) => input.checked).map((input) => input.value);
  const show = (key, text) => { document.querySelector(key).textContent = text; };
  const length = (km) => (units() === "mi" ? `${Math.round(km / 1.609344)} mi` : `${Math.round(km)} km`);
  const hours = (value) => `${Math.floor(value)}${value % 1 ? "½" : ""} hour${value > 1 ? "s" : ""}`;

  function describe() {
    const chosen = field("detour_km").value || "15";
    field("detour_km").replaceChildren(...[5, 15, 30].map((km) => el("option", { value: km }, `Up to ${length(km)}`)));
    field("detour_km").value = chosen;
    const drive = Number(field("hours").value), pace = Number(field("pace").value), electric = field("vehicle").value === "ev";
    const range = length(field("range_km").value);
    show("[data-for=hours]", hours(drive));
    show("[data-for=pace]", pace || "None");
    show("[data-for=range_km]", range);
    document.querySelector("[data-summary=range]").replaceChildren(range, el("span", { class: "wide" }, " range"));
    show("#range-label", electric ? "Range on a full charge" : "Range on a full tank");
    show("#range-note", electric ? "Short charging stops, often enough to stay between about 15% and 80%." : "Fill-ups are planned when the tank is nearly empty, or earlier if the next station is out of reach.");
    form.querySelector("[data-summary=pace]").textContent = `${hours(drive)} of driving, ${pace || "no"} sight${pace === 1 ? "" : "s"} a day`;
    const beds = [...form.querySelectorAll("[name=stay]:checked")].map((input) => input.dataset.short.replace("inns and b&bs", "inns"));
    form.querySelector("[data-summary=stay]").textContent = beds.join(", ") || "Nothing chosen";
    const avoid = ticked("avoid");
    show("[data-summary=avoid]", avoid.length ? `No ${avoid.join(" or ")}` : "Any road");
  }

  const prefs = () => ({
    start_date: field("start_date").value, depart: field("depart").value, hours: field("hours").value, pace: field("pace").value,
    priority: field("priority").value, detour_km: field("detour_km").value, units: units(), vehicle: field("vehicle").value,
    range_km: field("range_km").value, interests: ticked("interests"), stay: ticked("stay"), avoid: ticked("avoid"),
  });

  const store = () => (editing ? sessionStorage : localStorage); // private windows may refuse either
  function save() {
    try { store().setItem(KEY, JSON.stringify({ stops, prefs: prefs() })); } catch { /* private window */ }
  }

  // The homepage sends two names, with the exact spot when one was picked from the suggestions.
  function fromHome() {
    const query = new URLSearchParams(location.search);
    const read = (key) => {
      const stop = { name: (query.get(key) || "").trim().slice(0, 80) };
      const [region, lat, lon] = (query.get(`${key}_at`) || "").split("|");
      if (stop.name && lat && lon && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))) Object.assign(stop, { region, lat: Number(lat), lon: Number(lon) });
      return stop;
    };
    const from = read("from"), to = read("to");
    return from.name || to.name ? [from, { ...to, nights: 0 }] : null;
  }

  const iso = (date) => new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  function restore() {
    const today = new Date();
    field("start_date").min = iso(today);
    field("start_date").value = iso(new Date(today.getTime() + 7 * 864e5));
    let choice = navigator.language === "en-US" ? "mi" : "km";
    let saved = null;
    try { saved = JSON.parse(store().getItem(KEY)); } catch { /* nothing saved */ }
    saved ||= editing;
    try {
      if (saved?.stops?.length >= 2) stops = saved.stops;
      for (const [name, value] of Object.entries(saved?.prefs || {})) {
        if (name === "units") choice = value;
        else if (Array.isArray(value)) inputs(name).forEach((input) => { input.checked = value.includes(input.value); });
        else if (name === "detour_km") { describe(); field(name).value = value; }
        else if (name !== "start_date" || value >= iso(today)) field(name).value = value;
      }
    } catch { /* saved by an older version */ }
    if (!unitsKnown()) setUnits(choice);
    const classic = $("classic-trip"), asked = fromHome();
    if (classic) stops = JSON.parse(classic.textContent).stops;
    else if (asked) stops = asked;
    if (classic || asked) {
      history.replaceState(null, "", location.pathname); // reloading keeps later changes
      save();
    }
  }
  for (const part of [form, setup]) part.addEventListener("input", (event) => { if (event.target.name) { describe(); save(); } });
  document.addEventListener("units", () => { describe(); save(); if (found) drawOptions(document.querySelector("[name=option]:checked").value); });

  // One open box at a time, closed by clicking elsewhere or with Escape.
  const boxes = [...setup.querySelectorAll("details")];
  document.addEventListener("click", (event) => { for (const box of boxes) if (!box.contains(event.target)) box.open = false; });
  setup.addEventListener("keydown", (event) => {
    const box = event.key === "Escape" && event.target.closest("details[open]");
    if (box) { box.open = false; box.querySelector("summary").focus(); }
  });

  // --- Loading page: the wagon's place on the road is the percentage --------

  const loading = (() => {
    const page = $("loading"), road = $("loading-road"), behind = [...document.querySelectorAll(".top, #setup, #main, #fold, #map")];
    let frame = 0, at = 0, real = 0, heard = 0, began = 0, before = 0, expected = 1, finished = null;
    function place(value) {
      at = value;
      const percent = Math.floor(at * 100);
      page.style.setProperty("--at", at.toFixed(4));
      road.setAttribute("aria-valuenow", percent);
      $("loading-percent").textContent = `${percent}%`;
    }
    function step(now) {
      let goal = 1;
      if (!finished) {
        // Between reports from the server the car rolls on slowly. Without any, time is the guide.
        const since = (now - (heard || began)) / 1000;
        goal = heard ? real + Math.min(0.06, 0.98 - real) * (1 - Math.exp(-since / 4)) : 0.92 * (1 - Math.exp(-since / expected));
      }
      const passed = Math.min(0.1, (now - before) / 1000);
      before = now;
      place(Math.max(at, Math.min(1, at + Math.max((goal - at) * (1 - Math.exp(-passed * 5)), finished ? passed * 1.6 : 0))));
      if (finished && at >= 1) return finished();
      frame = requestAnimationFrame(step);
    }
    return {
      start(title, note, seconds, cancel) {
        cancelAnimationFrame(frame);
        real = heard = 0; finished = null; expected = seconds; began = before = performance.now();
        $("loading-title").textContent = title;
        $("loading-note").textContent = note;
        $("loading-cancel").hidden = !cancel;
        $("loading-cancel").onclick = cancel || null;
        place(0);
        page.hidden = false;
        for (const part of behind) part.inert = true;
        $("loading-title").focus();
        frame = requestAnimationFrame(step);
      },
      progress(share) { real = Math.max(real, share * 0.98); heard = performance.now(); },
      // Drive the last stretch, then carry on. Browsers stop drawing in a hidden tab, so never wait for the car there.
      arrive: () => new Promise((done) => {
        finished = done;
        if (document.hidden) done();
        else document.addEventListener("visibilitychange", done, { once: true });
      }),
      stop() { cancelAnimationFrame(frame); page.hidden = true; for (const part of behind) part.inert = false; },
    };
  })();

  // --- Finding routes ------------------------------------------------------

  function fail(id, message) {
    $(id).textContent = message;
    $(id).hidden = !message;
    if (message) unfold(); // the message sits beside the button, always in view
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
    const names = stops.filter((stop) => stop.name).map((stop) => stop.name);
    const placed = stops.filter((stop) => stop.lat !== undefined);
    const km = placed.slice(1).reduce((sum, stop, i) => sum + apart(placed[i], stop), 0);
    const stopper = new AbortController();
    loading.start(`${names[0]} to ${names.at(-1)}`, km > 2000 ? "Comparing roads. A trip this long can take a minute." : "Comparing roads.", 4 + km / 250, () => stopper.abort());
    try {
      found = await post("/api/routes/", { stops, prefs: prefs(), best_order: $("best-order").checked && stops.length > 3 }, { progress: loading.progress, signal: stopper.signal });
      await loading.arrive();
      loading.stop();
      showResults();
    } catch (error) {
      loading.stop();
      if (error.name === "AbortError") form.querySelector("[type=submit]").focus();
      else fail("plan-error", error.message);
    }
  });

  // Kilometres in a straight line. Close enough to guess how long the search takes.
  function apart(a, b) {
    const mid = Math.cos(((a.lat + b.lat) / 2) * (Math.PI / 180));
    return 111.2 * Math.hypot(a.lat - b.lat, (a.lon - b.lon) * mid);
  }

  // The markers at the top of the panel.
  function reach(step) {
    [...$("trail").children].forEach((item, i) => {
      item.classList.toggle("done", i < step);
      if (i === step) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    });
    $("main").scrollTo({ top: 0, behavior: "instant" });
    scrollTo({ top: 0, behavior: "instant" });
  }

  function showResults() {
    const names = found.stops.map((stop) => stop.name);
    $("results-title").textContent = `${names[0]} to ${names.at(-1)}`;
    $("notes").replaceChildren(...(found.notes.length ? [el("ul", { class: "notes" }, ...found.notes.map((note) => el("li", {}, note)))] : []));
    drawOptions(found.options[0].key);
    form.hidden = setup.hidden = true;
    results.hidden = false;
    $("clear-results").hidden = Boolean(editing);
    unfold();
    reach(1);
    fail("build-error", "");
    $("results-title").focus({ preventScroll: true });
    drawRoutes(found.options[0].key, true);
  }

  function drawOptions(chosen) {
    const range = length(field("range_km").value), fuel = field("vehicle").value === "ev" ? "a fast charger" : "gas";
    $("options").replaceChildren(...found.options.map((option) => {
      const facts = [length(option.distance_m / 1000)];
      if (option.highway >= 0.05) facts.push(`${Math.round(option.highway * 100)}% highway`);
      const wanted = ticked("interests");
      if (wanted.some((key) => key !== "photos")) facts.push(`${option.sights} sight${option.sights === 1 ? "" : "s"} nearby`);
      if (wanted.includes("photos")) facts.push(`${option.photos} photo spot${option.photos === 1 ? "" : "s"}`);
      if (option.gap_m) facts.push(`${length(option.gap_m / 1000)} without ${fuel} on a ${range} range`);
      if (option.toll) facts.push("has tolls");
      if (option.ferry) facts.push("has a ferry");
      const past = option.via.length && !option.recommended ? `Goes past ${option.via.map((via) => via.name).join(", ")}.` : "";
      return el("label", { class: "option" },
        el("input", { type: "radio", name: "option", value: option.key, checked: option.key === chosen, onchange: () => drawRoutes(option.key, false) }),
        el("span", { class: "head" }, el("strong", {}, option.name), el("span", { class: "time" }, duration(option.duration_s))),
        option.recommended ? el("span", { class: "best" }, "Best match") : null,
        el("p", {}, option.reason || past),
        el("p", { class: "meta" }, facts.join(", ")));
    }));
  }

  function showForm() {
    found = null;
    results.hidden = true;
    form.hidden = setup.hidden = false;
    unfold();
    reach(0);
  }

  const duration = (seconds) => {
    const minutes = Math.round(seconds / 60);
    return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60 ? `${minutes % 60} min` : ""}`.trim();
  };

  $("back").addEventListener("click", () => {
    if ($("best-order").checked) { // carry on from the order that was found
      stops = found.stops;
      $("best-order").checked = false;
      save();
    }
    showForm();
    drawStops();
    list.querySelector(".grip").focus();
  });

  async function build(trip) {
    fail("build-error", "");
    loading.start("Planning each day", "Finding sights, places to sleep and fuel along the way.", 3);
    try {
      const option = document.querySelector("[name=option]:checked").value;
      const { url } = await post("/api/trips/", { token: found.token, option, trip });
      if (editing) try { store().removeItem(KEY); } catch { /* private window */ }
      await loading.arrive();
      location.href = url;
    } catch (error) {
      loading.stop();
      fail("build-error", error.message);
    }
  }
  $("build").addEventListener("click", () => build(editing?.slug));
  $("build-new")?.addEventListener("click", () => build());
  addEventListener("pageshow", (event) => { if (event.persisted) loading.stop(); });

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
    if (!placed.length) map.home();
    else map.fit(placed.map((stop) => [stop.lon, stop.lat]), 9);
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
