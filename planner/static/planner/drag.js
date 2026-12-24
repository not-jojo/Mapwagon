// Drag the rows of a list into another order. The road with its numbers stays where it is and the rows
// change places on it, so the number beside the gap always shows where the row will land.
window.RQ.sortable = (list, moved) => {
  const START = 4; // pixels before a press on the handle counts as a drag
  const EDGE = 70; // this close to the edge of the panel, the panel scrolls
  let drag = null;

  const total = (numbers) => numbers.reduce((sum, number) => sum + number, 0);
  const shift = (node, y) => { node.style.transform = y ? `translateY(${y}px)` : ""; };

  list.addEventListener("pointerdown", (event) => {
    const grip = event.target.closest(".grip");
    if (!grip || event.button || drag) return;
    const slots = [...list.children], from = slots.indexOf(grip.closest("li"));
    drag = { grip, slots, from, to: from, id: event.pointerId, startY: event.clientY, y: event.clientY, lifted: false };
    grip.setPointerCapture(event.pointerId);
    grip.addEventListener("pointermove", follow);
    grip.addEventListener("pointerup", drop);
    grip.addEventListener("pointercancel", cancel);
  });

  function follow(event) {
    if (event.pointerId !== drag.id) return;
    drag.y = event.clientY;
    if (!drag.lifted && Math.abs(drag.y - drag.startY) > START) lift();
  }

  function lift() {
    document.activeElement?.blur(); // closes suggestions, and the keyboard of a phone
    const { slots, from } = drag, top = list.getBoundingClientRect().top;
    const rows = slots.map((slot) => slot.querySelector(".stop-row"));
    const boxes = rows.map((row) => row.getBoundingClientRect());
    Object.assign(drag, {
      lifted: true, rows, tops: boxes.map((box) => box.top - top), heights: boxes.map((box) => box.height),
      space: boxes[1].top - boxes[0].bottom, hold: drag.startY - boxes[from].top,
    });
    const gap = document.createElement("span");
    gap.className = "gap";
    gap.style.height = `${drag.heights[from]}px`;
    slots[from].prepend(gap);
    drag.gap = gap;
    rows[from].classList.add("held");
    list.classList.add("sorting");
    document.addEventListener("keydown", escape, true);
    arrange(from);
    drag.frame = requestAnimationFrame(step);
  }

  // The rows in their order with the held one at place `to`.
  const order = (to) => {
    const others = drag.rows.map((_, i) => i).filter((i) => i !== drag.from);
    return [...others.slice(0, to), drag.from, ...others.slice(to)];
  };
  const topAt = (to) => total(order(to).slice(0, to).map((i) => drag.heights[i] + drag.space));

  function step() {
    const list_top = list.getBoundingClientRect().top, { from, heights, tops } = drag;
    const last = topAt(drag.rows.length - 1);
    const top = Math.min(last + 14, Math.max(-14, drag.y - drag.hold - list_top));
    shift(drag.rows[from], top - tops[from]);
    let to = 0;
    for (let i = 1; i < heights.length; i++) if (Math.abs(topAt(i) - top) < Math.abs(topAt(to) - top)) to = i;
    if (to !== drag.to) arrange(to);
    scroll();
    drag.frame = requestAnimationFrame(step);
  }

  function arrange(to) {
    const { slots, rows, from, heights, space, tops } = drag;
    drag.to = to;
    let top = 0;
    order(to).forEach((i, place) => {
      if (i === from) shift(drag.gap, top - tops[from]);
      else shift(rows[i], top - tops[i]);
      shift(slots[place].querySelector(".sign, .dot"), top - tops[place]); // only moves where rows differ in height
      slots[place].classList.toggle("here", place === to);
      top += heights[i] + space;
    });
  }

  function scroll() {
    const panel = list.closest(".panel"), own = getComputedStyle(panel).overflowY === "auto";
    const box = panel.getBoundingClientRect(), action = panel.querySelector(".action:not([hidden])")?.offsetHeight || 0;
    const top = Math.max(0, own ? box.top : 0) + EDGE, bottom = Math.min(innerHeight, own ? box.bottom : innerHeight) - action - EDGE;
    const rows = list.getBoundingClientRect();
    // Never further than the ends of the list.
    const above = Math.min(top - drag.y, top - rows.top), below = Math.min(drag.y - bottom, rows.bottom - bottom);
    const by = above > 0 ? -above : below > 0 ? below : 0;
    if (by) (own ? panel : window).scrollBy({ top: Math.max(-14, Math.min(14, by / 5)), behavior: "instant" });
  }

  function finish(to) {
    const { grip, from, lifted, frame } = drag;
    cancelAnimationFrame(frame);
    grip.removeEventListener("pointermove", follow);
    grip.removeEventListener("pointerup", drop);
    grip.removeEventListener("pointercancel", cancel);
    document.removeEventListener("keydown", escape, true);
    drag = null;
    if (!lifted) return;
    moved(from, to); // draws the list again, starting from where everything is now
    list.classList.remove("sorting");
  }
  const drop = () => finish(drag.to);
  const cancel = () => finish(drag.from);
  function escape(event) {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    cancel();
  }
};
