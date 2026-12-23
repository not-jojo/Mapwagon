// Shared by the planner and trip pages.
window.RQ = (() => {
  const css = getComputedStyle(document.documentElement);
  const colour = (name) => css.getPropertyValue(name).trim();

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    node.append(...children.filter((child) => child !== null && child !== undefined));
    return node;
  }

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `#i-${name}`);
    svg.setAttribute("aria-hidden", "true");
    svg.append(use);
    return svg;
  }

  function decode(text) {
    const points = [];
    let index = 0, lat = 0, lon = 0;
    const next = () => {
      let shift = 0, result = 0, byte;
      do { byte = text.charCodeAt(index++) - 63; result |= (byte & 31) << shift; shift += 5; } while (byte >= 32);
      return result & 1 ? ~(result >> 1) : result >> 1;
    };
    while (index < text.length) { lat += next(); lon += next(); points.push([lon / 1e5, lat / 1e5]); }
    return points;
  }

  function bounds(points) {
    let west = 180, south = 90, east = -180, north = -90;
    for (const [lon, lat] of points) {
      west = Math.min(west, lon); east = Math.max(east, lon);
      south = Math.min(south, lat); north = Math.max(north, lat);
    }
    return [[west, south], [east, north]];
  }

  // With `progress`, the server may answer line by line and say how far along it is.
  async function post(url, body, { progress, signal } = {}) {
    const token = document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    const lost = (error) => (error.name === "AbortError" ? error : new Error("Could not reach RoadQuest. Check your connection and try again."));
    let reply;
    try {
      reply = await fetch(url, { method: "POST", signal, headers: { "Content-Type": "application/json", "X-CSRFToken": token, Accept: progress ? "application/x-ndjson, application/json" : "application/json" }, body: JSON.stringify(body) });
    } catch (error) {
      throw lost(error);
    }
    if (reply.headers.get("Content-Type")?.includes("ndjson")) {
      const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
      let text = "";
      for (;;) {
        const { value, done } = await reader.read().catch((error) => { throw lost(error); });
        text += value || "";
        const lines = text.split("\n");
        text = lines.pop();
        for (const message of lines.filter(Boolean).map((row) => JSON.parse(row))) {
          if (message.error) throw new Error(message.error);
          if (message.done) return message.done;
          progress(message.progress);
        }
        if (done) throw lost({});
      }
    }
    const data = await reply.json().catch(() => null);
    if (!reply.ok || !data) throw new Error(data?.error || "Something went wrong. Try again in a minute.");
    return data;
  }

  // --- Kilometres or miles, chosen at the top of every page ----------------

  const switches = [...document.querySelectorAll("#units input")];
  const units = () => switches.find((input) => input.checked)?.value || "km";
  const unitsKnown = () => /(?:^|; )rq_units=(?:km|mi)/.test(document.cookie);
  function distance(metres) {
    const value = metres / (units() === "mi" ? 1609.344 : 1000);
    return `${value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString("en-US")} ${units()}`;
  }
  function setUnits(value) {
    for (const input of switches) input.checked = input.value === value;
    document.cookie = `rq_units=${value}; path=/; max-age=31536000; samesite=lax${location.protocol === "https:" ? "; secure" : ""}`;
    for (const node of document.querySelectorAll("data.distance")) node.textContent = distance(Number(node.value));
    document.dispatchEvent(new Event("units"));
  }
  for (const input of switches) input.addEventListener("change", () => setUnits(input.value));

  // --- Suggestions under a place field -------------------------------------

  // `typed` hears every change, `picked` hears the place someone chooses.
  let serial = 0;
  function suggest(input, box, { typed, picked }) {
    const id = `suggest-${++serial}`;
    let menu = null, places = [], active = -1, timer = 0, asked = 0;
    for (const [key, value] of Object.entries({ role: "combobox", "aria-expanded": "false", "aria-autocomplete": "list" })) input.setAttribute(key, value);
    const close = () => { menu?.remove(); menu = null; active = -1; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
    const mark = (to) => {
      active = (to + places.length) % places.length;
      [...menu.children].forEach((item, i) => item.setAttribute("aria-selected", i === active));
      input.setAttribute("aria-activedescendant", `${id}-${active}`);
    };
    const choose = (place) => { close(); picked(place); };
    input.addEventListener("input", () => {
      const text = input.value.trim();
      input.removeAttribute("aria-invalid");
      clearTimeout(timer);
      typed(text);
      if (text.length < 2) return close();
      timer = setTimeout(async () => {
        const turn = ++asked;
        let found = [];
        try {
          const reply = await fetch(`/api/places/?q=${encodeURIComponent(text.toLowerCase())}`);
          found = (await reply.json()).places || [];
        } catch { /* no suggestions, the name still works */ }
        if (turn !== asked || document.activeElement !== input) return;
        close();
        places = found;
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

  // --- Folding the panel away ----------------------------------------------

  // Beside the map on a computer. On a phone the plan and the map take turns, so remember the place in the plan.
  const fold = document.getElementById("fold");
  let readTo = 0;
  fold?.addEventListener("click", () => {
    const folded = !document.body.classList.contains("folded");
    if (folded) readTo = scrollY;
    document.body.classList.toggle("folded", folded);
    fold.setAttribute("aria-expanded", String(!folded));
    fold.querySelector(".wide-text").textContent = folded ? "Show plan" : "Hide plan";
    fold.querySelector(".small-text").textContent = folded ? "Back to plan" : "Map";
    if (!folded) scrollTo({ top: readTo, behavior: "instant" });
  });
  const folded = () => document.body.classList.contains("folded");
  const unfold = () => { if (folded()) fold.click(); };
  const showMap = () => { if (!folded() && matchMedia("(max-width: 899px)").matches) fold.click(); };

  // --- Map -----------------------------------------------------------------

  const HOME = { center: [-105, 47], zoom: 3 };
  const SATELLITE = {
    type: "raster", tileSize: 256, maxzoom: 14, tiles: ["https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg"],
    attribution: '<a href="https://s2maps.eu">Sentinel-2 cloudless</a> by EOX (modified Copernicus Sentinel data 2016 and 2017)',
  };
  const HEIGHTS = {
    type: "raster-dem", encoding: "terrarium", tileSize: 256, maxzoom: 13, tiles: ["https://elevation-tiles-prod.s3.amazonaws.com/terrarium/{z}/{x}/{y}.png"],
    attribution: '<a href="https://github.com/tilezen/joerd/blob/master/docs/attribution.md">Terrain Tiles</a>',
  };

  // Buttons on the map for satellite pictures and mountains in 3D. Tiles load on first use.
  function viewButtons(map) {
    const button = (text, title, change) => {
      const node = el("button", { type: "button", "aria-pressed": "false", title, onclick: () => {
        const on = node.getAttribute("aria-pressed") !== "true";
        node.setAttribute("aria-pressed", String(on));
        change(on);
      } }, text);
      return node;
    };
    const satellite = button("Satellite", "Show satellite pictures", (on) => {
      if (on && !map.getSource("satellite")) {
        map.addSource("satellite", SATELLITE);
        map.addLayer({ id: "satellite", type: "raster", source: "satellite" }, map.getLayer("hills") ? "hills" : "others");
      }
      map.setLayoutProperty("satellite", "visibility", on ? "visible" : "none");
    });
    const relief = button("3D", "Show mountains in 3D. Drag with the right mouse button or two fingers to look around.", (on) => {
      if (on && !map.getSource("heights")) {
        map.addSource("heights", HEIGHTS);
        map.addSource("shade", HEIGHTS);
        map.addLayer({ id: "hills", type: "hillshade", source: "shade", paint: { "hillshade-exaggeration": 0.35, "hillshade-shadow-color": "#4b5a55" } }, "others");
      }
      map.setLayoutProperty("hills", "visibility", on ? "visible" : "none");
      map.setTerrain(on ? { source: "heights", exaggeration: 1.4 } : null);
      map.dragRotate[on ? "enable" : "disable"]();
      map.touchZoomRotate[on ? "enableRotation" : "disableRotation"]();
      map.touchPitch[on ? "enable" : "disable"]();
      map.easeTo({ pitch: on ? 58 : 0, bearing: 0, duration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 900 });
    });
    const box = el("div", { class: "maplibregl-ctrl maplibregl-ctrl-group views" }, satellite, relief);
    map.addControl({ onAdd: () => box, onRemove: () => box.remove() }, "top-left");
  }

  // The plain grey map in the colours of the land: meadows, forests, lakes, and mountains in relief from afar.
  const LAND = {
    background: { "background-color": "#e7f0d6" },
    park: { "fill-color": "#c5e2a6", "fill-opacity": 0.8 },
    water: { "fill-color": "#9ad2da" },
    landcover_wood: { "fill-color": "#b3d591", "fill-opacity": 0.75 },
    landcover_glacier: { "fill-color": "#fbfefd" },
    landcover_ice_shelf: { "fill-color": "#fbfefd" },
    landuse_residential: { "fill-color": "#e6e4d2" },
    waterway: { "line-color": "#86c5d1" },
    building: { "fill-color": "#ddd9c4", "fill-outline-color": "#cbc6ad" },
    road_area_pier: { "fill-color": "#e7f0d6" },
    road_pier: { "line-color": "#e7f0d6" },
    highway_motorway_subtle: { "line-color": "#c9b98a" },
    highway_major_subtle: { "line-color": "#d3cbab" },
    boundary_2: { "line-color": "#7f9586" },
    boundary_3: { "line-color": "#9db0a0" },
  };
  function lush(style) {
    const layers = style.layers.map((layer) => {
      const paint = { ...layer.paint, ...LAND[layer.id] };
      if (layer.id.startsWith("water_name") || layer.id === "waterway_line_label") Object.assign(paint, { "text-color": "#1f6474", "text-halo-color": "rgba(255,255,255,.55)" });
      else if (layer.id.startsWith("label_")) Object.assign(paint, { "text-color": "#17322a", "text-halo-color": "rgba(247,251,240,.9)" });
      return { ...layer, paint };
    });
    if (style.sources.ne2_shaded) {
      layers.splice(1, 0, { id: "relief", type: "raster", source: "ne2_shaded", maxzoom: 8, paint: { "raster-opacity": ["interpolate", ["linear"], ["zoom"], 3, 0.62, 6, 0.5, 8, 0], "raster-saturation": 0.25 } });
    }
    return { ...style, layers };
  }

  const line = (points) => ({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: points } });
  const nothing = { type: "FeatureCollection", features: [] };

  // Resolves to a small drawing helper, or null when the browser cannot show a map.
  async function openMap(box) {
    try {
      const gl = await import(new URL(box.dataset.library, location.href).href);
      gl.setWorkerUrl(new URL(box.dataset.worker, location.href).href);
      const map = new gl.Map({ container: box, ...HOME, maxPitch: 70, attributionControl: { compact: true } });
      map.setStyle("https://tiles.openfreemap.org/styles/positron", { transformStyle: (_, style) => lush(style) });
      map.addControl(new gl.NavigationControl({ showCompass: false }), "top-right");
      map.dragRotate.disable();
      map.touchZoomRotate.disableRotation();
      map.touchPitch.disable();
      await new Promise((done, fail) => { map.once("load", done); setTimeout(() => fail(new Error("slow map")), 25000); });
      const under = map.getStyle().layers.find((layer) => layer.type === "symbol")?.id;
      const width = (far, near) => ["interpolate", ["linear"], ["zoom"], 4, far, 9, near];
      const round = { "line-cap": "round", "line-join": "round" };
      for (const id of ["others", "road"]) map.addSource(id, { type: "geojson", data: nothing });
      map.addLayer({ id: "others", type: "line", source: "others", layout: round, paint: { "line-color": "#7a8c80", "line-width": width(3, 5) } }, under);
      map.addLayer({ id: "edge", type: "line", source: "road", layout: round, paint: { "line-color": "#fff", "line-width": width(7, 13) } }, under);
      map.addLayer({ id: "road", type: "line", source: "road", layout: round, paint: { "line-color": colour("--asphalt"), "line-width": width(4.5, 9) } }, under);
      map.addLayer({ id: "centre", type: "line", source: "road", paint: { "line-color": colour("--yellow"), "line-width": width(1, 1.8), "line-dasharray": [5, 4] } }, under);
      viewButtons(map);

      let pins = [];
      return {
        map,
        road: (points, others = []) => {
          map.getSource("road").setData(points ? line(points) : nothing);
          map.getSource("others").setData({ type: "FeatureCollection", features: others.map(line) });
        },
        fit: (points, maxZoom = 12) => {
          if (!points.length) return;
          const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
          map.fitBounds(bounds(points), { padding: Math.min(64, box.clientWidth / 8), maxZoom, duration: still ? 0 : 700 });
        },
        home: () => map.easeTo({ ...HOME, duration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 700 }),
        clear: () => { pins.forEach((pin) => pin.remove()); pins = []; },
        pin: (node, lon, lat, text) => {
          const marker = new gl.Marker({ element: node }).setLngLat([lon, lat]).addTo(map);
          node.setAttribute("aria-label", text);
          node.removeAttribute("role");
          const popup = new gl.Popup({ closeButton: false, closeOnClick: false, offset: 18, focusAfterOpen: false }).setText(text);
          const show = () => popup.setLngLat([lon, lat]).addTo(map);
          node.addEventListener("mouseenter", show);
          node.addEventListener("focus", show);
          node.addEventListener("mouseleave", () => popup.remove());
          node.addEventListener("blur", () => popup.remove());
          pins.push({ remove: () => { popup.remove(); marker.remove(); } });
        },
      };
    } catch (error) {
      console.warn("Map unavailable", error);
      box.replaceChildren(el("p", { class: "map-off" }, "The map could not load. Planning still works without it."));
      return null;
    }
  }

  return { el, icon, decode, post, openMap, suggest, units, unitsKnown, setUnits, distance, unfold, showMap };
})();
