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

  // --- Folding the panel away ----------------------------------------------

  const fold = document.getElementById("fold");
  fold?.addEventListener("click", () => {
    const folded = document.body.classList.toggle("folded");
    fold.setAttribute("aria-expanded", String(!folded));
    fold.querySelector("span").textContent = folded ? "Show plan" : "Hide plan";
  });
  const unfold = () => { if (document.body.classList.contains("folded")) fold.click(); };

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

  const line = (points) => ({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: points } });
  const nothing = { type: "FeatureCollection", features: [] };

  // Resolves to a small drawing helper, or null when the browser cannot show a map.
  async function openMap(box) {
    try {
      const gl = await import(new URL(box.dataset.library, location.href).href);
      gl.setWorkerUrl(new URL(box.dataset.worker, location.href).href);
      const map = new gl.Map({ container: box, style: "https://tiles.openfreemap.org/styles/positron", ...HOME, maxPitch: 70, attributionControl: { compact: true } });
      map.addControl(new gl.NavigationControl({ showCompass: false }), "top-right");
      map.dragRotate.disable();
      map.touchZoomRotate.disableRotation();
      map.touchPitch.disable();
      await new Promise((done, fail) => { map.once("load", done); setTimeout(() => fail(new Error("slow map")), 25000); });
      const under = map.getStyle().layers.find((layer) => layer.type === "symbol")?.id;
      const width = (far, near) => ["interpolate", ["linear"], ["zoom"], 4, far, 9, near];
      const round = { "line-cap": "round", "line-join": "round" };
      for (const id of ["others", "road"]) map.addSource(id, { type: "geojson", data: nothing });
      map.addLayer({ id: "others", type: "line", source: "others", layout: round, paint: { "line-color": "#8d9995", "line-width": width(3, 5) } }, under);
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

  return { el, icon, decode, post, openMap, units, unitsKnown, setUnits, distance, unfold };
})();
