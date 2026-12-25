// SPDX-License-Identifier: Apache-2.0
// What was seen and, above all, what was not: state edges and stimulus against state.

import { h, s, card, table, getJson, hover, number } from "./dom.js";

const SIZE = { width: 640, height: 460, radius: 170, node: 46 };

function place(states) {
  return new Map(states.map((name, i) => {
    const angle = (2 * Math.PI * i) / states.length - Math.PI / 2;
    return [name, {
      x: SIZE.width / 2 + SIZE.radius * 1.45 * Math.cos(angle),
      y: SIZE.height / 2 + SIZE.radius * Math.sin(angle),
    }];
  }));
}

function kind(edge) {
  if (edge.allowed === false) return "forbidden";
  return edge.count ? "seen" : "unseen";
}

const EDGE_WORDS = { seen: "seen", unseen: "allowed, never seen", forbidden: "✕ seen but not allowed" };

function arrow(edge, from, to) {
  const length = Math.hypot(to.x - from.x, to.y - from.y) || 1;
  const nx = -(to.y - from.y) / length;
  const ny = (to.x - from.x) / length;
  const bend = { x: (from.x + to.x) / 2 + nx * 22, y: (from.y + to.y) / 2 + ny * 22 };
  const trim = (end, other, by) => {
    const d = Math.hypot(other.x - end.x, other.y - end.y) || 1;
    return { x: end.x + ((other.x - end.x) / d) * by, y: end.y + ((other.y - end.y) / d) * by };
  };
  const a = trim(from, bend, SIZE.node * 0.8);
  const b = trim(to, bend, SIZE.node);
  const type = kind(edge);
  const path = s("path", { class: `edge-${type}`, d: `M${a.x},${a.y}Q${bend.x},${bend.y} ${b.x},${b.y}`,
    "marker-end": `url(#head-${type})`, tabindex: "0",
    "aria-label": `${edge.from} to ${edge.to}: ${EDGE_WORDS[type]}, met ${edge.count} times` });
  const parts = [hover(path, [`${edge.from} → ${edge.to}`, `${EDGE_WORDS[type]}, met in ${edge.count} runs`])];
  if (type === "forbidden") parts.push(s("text", { x: bend.x, y: bend.y, "text-anchor": "middle" }, "✕"));
  return parts;
}

function head(type) {
  return s("marker", { id: `head-${type}`, viewBox: "0 0 8 8", refX: "7", refY: "4", markerWidth: "9", markerHeight: "9",
    orient: "auto", markerUnits: "userSpaceOnUse" }, s("path", { class: `head-${type}`, d: "M0,0L8,4L0,8z" }));
}

function legend(hasAllowed) {
  const sample = (type) => s("svg", { width: 28, height: 10 }, s("line", { class: `edge-${type}`, x1: 0, y1: 5, x2: 28, y2: 5 }));
  const kinds = hasAllowed ? ["seen", "unseen", "forbidden"] : ["seen"];
  return h("div", { class: "legend" }, kinds.map((type) => h("span", null, sample(type), EDGE_WORDS[type])));
}

function graph(data) {
  if (!data.states.length) return card("State graph", h("p", { class: "muted" }, "No state has been seen yet."));
  const at = place(data.states);
  const svg = s("svg", { viewBox: `0 0 ${SIZE.width} ${SIZE.height}`, width: SIZE.width, class: "graph", role: "group",
    "aria-label": "Vehicle states and transitions" });
  svg.append(s("defs", null, head("seen"), head("unseen"), head("forbidden")));
  for (const edge of data.edges) {
    if (at.has(edge.from) && at.has(edge.to)) svg.append(...arrow(edge, at.get(edge.from), at.get(edge.to)));
  }
  for (const [name, p] of at) {
    svg.append(s("ellipse", { class: "node", cx: p.x, cy: p.y, rx: SIZE.node, ry: 20 }),
      s("text", { class: "node-label", x: p.x, y: p.y + 4, "text-anchor": "middle" }, name));
  }
  const unseen = data.edges.filter((e) => e.allowed && !e.count).length;
  const note = data.has_allowed
    ? `${unseen} of ${data.edges.filter((e) => e.allowed).length} allowed edges never seen. Rule source: ${data.allowed_source}.`
    : `Seen edges only: ${data.allowed_source}.`;
  return card("State graph", h("p", { class: "muted" }, note), h("div", { class: "scroll", tabindex: "0" }, svg), legend(data.has_allowed),
    h("details", null, h("summary", null, "Edges as a table"), table([
      { label: "From", cell: (e) => e.from },
      { label: "To", cell: (e) => e.to },
      { label: "Status", cell: (e) => EDGE_WORDS[kind(e)] },
      { label: "Runs", num: true, cell: (e) => number(e.count, 0) },
    ], data.edges)));
}

function matrix(data) {
  if (!data.stimuli.length) {
    return card("Stimulus against state", h("p", { class: "muted" }, "No stimulus has been applied yet."));
  }
  const counts = new Map(data.matrix.map((cell) => [`${cell.stimulus}|${cell.state}`, cell.count]));
  const top = Math.max(1, ...counts.values());
  const level = (n) => (n ? Math.min(4, 1 + Math.floor((3 * Math.log(n)) / Math.log(top + 1))) : 0);
  const states = data.states;
  const holes = data.stimuli.length * states.length - data.matrix.length;
  const rows = data.stimuli.map((stimulus) => h("tr", null, h("th", { scope: "row" }, stimulus), states.map((state) => {
    const n = counts.get(`${stimulus}|${state}`) || 0;
    return hover(h("td", { class: `heat heat-${level(n)}`, tabindex: "0" }, String(n)),
      [`${stimulus} in ${state}`, n ? `met in ${n} runs` : "never met"]);
  })));
  return card("Stimulus against state",
    h("p", { class: "muted" }, `Runs that applied the stimulus in the state. ${holes} pairs never met (hatched).`),
    h("div", { class: "scroll", tabindex: "0" }, h("table", null,
      h("thead", null, h("tr", null, h("th", null, "Stimulus"), states.map((state) => h("th", { scope: "col" }, state)))),
      h("tbody", null, rows))));
}

function groups(data) {
  const entries = Object.entries(data.groups);
  return card(`Features by group (${data.total})`, entries.length ? entries.map(([name, list]) => h("details", null,
    h("summary", null, `${name}: ${list.length}`), table([
      { label: "Feature", cell: (f) => f.name },
      { label: "Runs", num: true, cell: (f) => number(f.count, 0) },
    ], list))) : h("p", { class: "muted" }, "No feature yet."));
}

export function coverageView(main) {
  const holder = h("div", null, h("p", { class: "muted" }, "Loading…"));
  main.append(holder);
  let drawn = "";

  async function load() {
    try {
      const data = await getJson("/api/coverage");
      const key = JSON.stringify(data);
      if (key === drawn) return;
      drawn = key;
      holder.replaceChildren(h("div", { class: "grid" }, graph(data), matrix(data)), groups(data));
    } catch {
      // The banner of the campaign stream says that the source is lost.
    }
  }

  load();
  const timer = setInterval(load, 3000);
  return { destroy: () => clearInterval(timer) };
}
