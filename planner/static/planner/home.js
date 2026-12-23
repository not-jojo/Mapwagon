(() => {
  const { suggest } = window.RQ;
  const form = document.getElementById("start");

  for (const key of ["from", "to"]) {
    const input = form.elements[key], spot = form.elements[`${key}_at`];
    suggest(input, input.parentElement, {
      typed: () => { spot.value = ""; },
      picked: (place) => {
        input.value = place.name;
        spot.value = [place.region || "", place.lat, place.lon].join("|");
        const next = key === "from" && !form.elements.to.value ? form.elements.to : form.querySelector("button");
        next.focus();
      },
    });
  }

  // Someone who planned here before can go straight back to it.
  try {
    const names = (JSON.parse(localStorage.getItem("roadquest-plan"))?.stops || []).map((stop) => stop.name).filter(Boolean);
    if (names.length > 1) {
      const link = document.getElementById("carry-on");
      link.textContent = `Carry on with ${names[0]} to ${names.at(-1)}`;
      link.hidden = false;
    }
  } catch { /* nothing saved */ }
})();
