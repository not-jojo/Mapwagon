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

  async function post(url, body) {
    const token = document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    let reply;
    try {
      reply = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": token }, body: JSON.stringify(body) });
    } catch {
      throw new Error("Could not reach RoadQuest. Check your connection and try again.");
    }
    const data = await reply.json().catch(() => null);
    if (!reply.ok || !data) throw new Error(data?.error || "Something went wrong. Try again in a minute.");
    return data;
  }

  const line = (points) => ({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: points } });
  const nothing = { type: "FeatureCollection", features: [] };

  // Resolves to a small drawing helper, or null when the browser cannot show a map.
  async function openMap(box) {
    try {
      const gl = await import(new URL(box.dataset.library, location.href).href);
      gl.setWorkerUrl(new URL(box.dataset.worker, location.href).href);
      const map = new gl.Map({ container: box, style: "https://tiles.openfreemap.org/styles/positron", center: [-105, 47], zoom: 3, attributionControl: { compact: true } });
      map.addControl(new gl.NavigationControl({ showCompass: false }), "top-right");
      map.dragRotate.disable();
      map.touchZoomRotate.disableRotation();
      await new Promise((done, fail) => { map.once("load", done); setTimeout(() => fail(new Error("slow map")), 25000); });
      const under = map.getStyle().layers.find((layer) => layer.type === "symbol")?.id;
      const width = (far, near) => ["interpolate", ["linear"], ["zoom"], 4, far, 9, near];
      const round = { "line-cap": "round", "line-join": "round" };
      for (const id of ["others", "road"]) map.addSource(id, { type: "geojson", data: nothing });
      map.addLayer({ id: "others", type: "line", source: "others", layout: round, paint: { "line-color": "#8d9995", "line-width": width(3, 5) } }, under);
      map.addLayer({ id: "road", type: "line", source: "road", layout: round, paint: { "line-color": colour("--asphalt"), "line-width": width(4.5, 9) } }, under);
      map.addLayer({ id: "centre", type: "line", source: "road", paint: { "line-color": colour("--yellow"), "line-width": width(1, 1.8), "line-dasharray": [5, 4] } }, under);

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

  return { el, icon, decode, post, openMap };
})();
