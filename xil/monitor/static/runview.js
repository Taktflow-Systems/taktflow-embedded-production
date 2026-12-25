// SPDX-License-Identifier: Apache-2.0
// The view of one stream, shared by replay and live: top view, time line, chosen signals and the events.

import { h, s, card, table, status, hover, number, seconds, WORDS } from "./dom.js";
import { lineChart } from "./chart.js";
import { createScene } from "./scene.js";

const MAX_SIGNALS = 12;
// Shown first when nothing was chosen yet, one signal per pattern: what is asked and what the vehicle does.
const TELLING = [/pedal|torque.*(command|pct)|duty/i, /rpm/i, /motor.*current/i, /steer.*angle/i, /brake.*(pos|pct)/i, /relay/i];
const HOUSEKEEPING = /E2E|CRC|Alive|Count|ECU_ID/i;
const LANES = [["stimulus", "Stimuli"], ["state", "State"], ["verdict", "Verdicts"]];
const LEFT = 70;

const shortSeconds = (us) => `${number(us / 1e6, 2)} s`;

function events(view, stateNames) {
  const name = (value) => stateNames?.[String(value)] || String(value);
  const out = [
    ...view.stimuli.map((e) => ({ t: e.t_us, lane: "stimulus", type: "stimulus",
      text: `${e.action} ${JSON.stringify(e.args || {})}${e.for_ms ? ` for ${e.for_ms} ms` : ""}` })),
    ...view.states.map((e) => ({ t: e.t_us, lane: "state", type: "state", text: name(e.value) })),
    ...view.verdicts.map((e) => ({ t: e.t_us, lane: "verdict", type: e.status, status: e.status,
      text: `${e.oracle}: ${e.message}${e.requirement ? ` (${e.requirement})` : ""}` })),
  ];
  return out.sort((a, b) => a.t - b.t);
}

function shape(event, x, y) {
  const cls = `mark mark-${event.type}`;
  if (event.lane === "stimulus") return s("path", { class: cls, d: `M${x - 6},${y - 6}H${x + 6}L${x},${y + 7}z` });
  if (event.lane === "state") return s("rect", { class: cls, x: x - 4, y: y - 8, width: 8, height: 16, rx: 2 });
  if (event.type === "fail") {
    return s("path", { class: cls, d: `M${x - 7},${y - 4}l3,-3l4,4l4,-4l3,3l-4,4l4,4l-3,3l-4,-4l-4,4l-3,-3l4,-4z` });
  }
  return s("circle", { class: cls, cx: x, cy: y, r: 6 });
}

function timeline(list, range, width, onSeek) {
  const [from, to] = range;
  const x = (t) => LEFT + ((t - from) / (to - from || 1)) * (width - LEFT - 14);
  const svg = s("svg", { viewBox: `0 0 ${width} 100`, width, height: 100, role: "group", "aria-label": "Time line" });
  LANES.forEach(([lane, label], i) => {
    const y = 16 + i * 28;
    svg.append(s("text", { x: 0, y: y + 4 }, label), s("line", { class: "grid-line", x1: LEFT, x2: width - 14, y1: y, y2: y }));
    const inLane = list.filter((e) => e.lane === lane);
    for (const [index, event] of inLane.entries()) {
      const at = x(Math.max(from, event.t));
      const next = inLane[index + 1];
      const node = shape(event, at, y);
      node.setAttribute("tabindex", "0");
      node.setAttribute("aria-label", `${label} at ${seconds(event.t)}: ${event.type}, ${event.text}`);
      node.addEventListener("click", () => onSeek?.(event.t));
      node.addEventListener("keydown", (key) => key.key === "Enter" && onSeek?.(event.t));
      svg.append(hover(node, [`${seconds(event.t)} ${WORDS[event.status] || ""}`.trim(), event.text]));
      // A state is named when it lasts long enough on the line for its name; the table below lists all of them.
      if (lane === "state" && at < width - 60 && (!next || x(next.t) - at > 8 + 7 * event.text.length)) {
        svg.append(s("text", { x: at + 8, y: y - 5 }, event.text));
      }
    }
  });
  const cursor = s("line", { class: "cursor", y1: 4, y2: 92, visibility: "hidden" });
  svg.append(cursor);
  svg.setCursor = (at) => {
    cursor.setAttribute("x1", x(at));
    cursor.setAttribute("x2", x(at));
    cursor.setAttribute("visibility", "visible");
  };
  return svg;
}

function signalPicker(onChange) {
  const chosen = new Set();
  const list = h("div", { class: "scroll short" });
  const filter = h("input", { type: "search", placeholder: "Filter signals", "aria-label": "Filter signals" });
  const count = h("span", { class: "muted" });
  let names = [];
  let touched = false;

  function draw() {
    const needle = filter.value.toLowerCase();
    list.replaceChildren(...names.filter((n) => n.toLowerCase().includes(needle)).map((name) => {
      const box = h("input", { type: "checkbox", checked: chosen.has(name),
        disabled: !chosen.has(name) && chosen.size >= MAX_SIGNALS });
      box.addEventListener("change", () => {
        touched = true;
        if (box.checked) chosen.add(name);
        else chosen.delete(name);
        draw();
        onChange();
      });
      return h("label", { class: "pick" }, box, ` ${name}`);
    }));
    count.textContent = `${chosen.size} of ${names.length} chosen (at most ${MAX_SIGNALS})`;
  }

  filter.addEventListener("input", draw);
  return {
    node: h("details", null, h("summary", null, "Choose signals"), h("div", { class: "row" }, filter, count), list),
    chosen: () => [...chosen],
    offer(all, preferred) {
      if (all.join("|") === names.join("|")) return false;
      names = all;
      const before = chosen.size;
      if (!touched) {
        const usable = all.filter((name) => !HOUSEKEEPING.test(name));
        const telling = TELLING.map((pattern) => usable.find((name) => pattern.test(name)));
        for (const name of [preferred, ...telling, ...usable].filter(Boolean)) {
          if (chosen.size >= 4) break;
          chosen.add(name);
        }
      }
      draw();
      return chosen.size !== before;
    },
  };
}

export function createRunView({ onSeek, onSignals }) {
  const scene = createScene();
  const lane = h("div");
  const plots = h("div", { class: "grid" });
  const rows = h("div");
  const picker = signalPicker(onSignals);
  const node = h("div", null,
    card("Vehicle", scene.node),
    card("Time line", lane),
    card("Signals", picker.node, plots),
    card("Events", rows));
  let data = null;
  let cursors = [];
  let at = 0;
  let listed = "";

  function seek(time) {
    at = time;
    if (!data) return;
    scene.show(data.view.truth, at);
    for (const chart of cursors) chart.setCursor?.(at);
  }

  function drawPlots(view, range) {
    const width = Math.max(280, (plots.clientWidth || 900) > 940 ? (plots.clientWidth - 14) / 2 : plots.clientWidth || 600);
    return picker.chosen().filter((name) => view.signals[name]).map((name) => {
      const chart = lineChart({ points: view.signals[name], label: name, width: width - 2, height: 120,
        xLabel: "at", xFormat: shortSeconds, step: true, range });
      return { holder: h("div", null, h("h3", null, name), chart), chart };
    });
  }

  function render(view, stateNames) {
    data = { view, stateNames };
    const added = picker.offer(view.signal_names, view.state_signal);
    const range = [view.start_us, Math.max(view.end_us, view.start_us + 1)];
    const busy = (element) => element.matches(":hover") || element.contains(document.activeElement);
    const list = events(view, stateNames);
    if (!busy(lane)) lane.replaceChildren(timeline(list, range, Math.max(320, lane.clientWidth || 1000), onSeek));
    if (!busy(plots)) {
      const made = drawPlots(view, range);
      plots.replaceChildren(...made.map((m) => m.holder));
      cursors = made.map((m) => m.chart);
    }
    cursors = [...cursors.filter((c) => c !== lane.firstChild), lane.firstChild];
    const key = `${list.length}:${list.at(-1)?.t}`;
    if (key !== listed) {
      listed = key;
      rows.replaceChildren(table([
        { label: "Time", num: true, cell: (e) => seconds(e.t) },
        { label: "Kind", cell: (e) => (e.status ? status(e.status) : e.lane) },
        { label: "What", cell: (e) => e.text },
      ], list, "No stimulus, state change or verdict recorded."));
    }
    return added;
  }

  return { node, render, seek, signals: () => picker.chosen(), redraw: () => data && (render(data.view, data.stateNames), seek(at)) };
}
