// SPDX-License-Identifier: Apache-2.0
// One series per chart: a line with crosshair and tooltip. Recorded points only.

import { h, s, number, tooltip } from "./dom.js";

const PAD = { left: 52, right: 14, top: 8, bottom: 22 };

function ticks(low, high) {
  const span = high - low || 1;
  const rough = span / 4;
  const unit = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((m) => m * unit).find((v) => v >= rough);
  const out = [];
  for (let value = Math.ceil(low / step) * step; value <= high + step * 1e-9; value += step) out.push(value);
  return out;
}

const short = (value) => (Math.abs(value) >= 10000 ? `${number(value / 1000)}K` : number(value, 3));

// points: [[x, y]]; step: a value holds until the next point; cursor: an x to mark.
export function lineChart({ points, label, width, height = 150, xLabel, xFormat = short, step = false, range, cursor }) {
  if (!points.length) return h("p", { class: "muted" }, `${label}: no values recorded.`);
  const [x0, x1] = range || [points[0][0], points.at(-1)[0]];
  let low = Math.min(0, ...points.map((p) => p[1]));
  let high = Math.max(...points.map((p) => p[1]));
  if (high === low) high = low + 1;
  const x = (value) => PAD.left + ((value - x0) / (x1 - x0 || 1)) * (width - PAD.left - PAD.right);
  const y = (value) => height - PAD.bottom - ((value - low) / (high - low)) * (height - PAD.top - PAD.bottom);
  const path = points.map((p, i) => {
    if (!i) return `M${x(p[0])},${y(p[1])}`;
    return step ? `H${x(p[0])}V${y(p[1])}` : `L${x(p[0])},${y(p[1])}`;
  });
  if (step && points.at(-1)[0] < x1) path.push(`H${x(x1)}`);
  const svg = s("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "img", tabindex: "0",
    "aria-label": `${label}, latest ${number(points.at(-1)[1], 3)}` });
  for (const value of ticks(low, high)) {
    svg.append(s("line", { class: "grid-line", x1: PAD.left, x2: width - PAD.right, y1: y(value), y2: y(value) }),
      s("text", { x: PAD.left - 6, y: y(value) + 4, "text-anchor": "end" }, short(value)));
  }
  const xs = ticks(x0, x1).filter((_, i, all) => width > 420 || i % 2 === 0 || all.length < 4);
  for (const value of xs) {
    const anchor = x(value) > width - PAD.right - 24 ? "end" : "middle";
    svg.append(s("text", { x: x(value), y: height - 6, "text-anchor": anchor }, xFormat(value)));
  }
  svg.append(s("line", { class: "axis", x1: PAD.left, x2: width - PAD.right, y1: y(low), y2: y(low) }),
    s("path", { class: "series", d: path.join("") }));
  if (points.length === 1) svg.append(s("circle", { class: "dot", r: 5, cx: x(points[0][0]), cy: y(points[0][1]) }));
  const mark = s("line", { class: "cursor", y1: PAD.top, y2: y(low), visibility: "hidden" });
  svg.append(mark);
  svg.setCursor = (at) => {
    mark.setAttribute("x1", x(at));
    mark.setAttribute("x2", x(at));
    mark.setAttribute("visibility", at >= x0 && at <= x1 ? "visible" : "hidden");
  };
  if (cursor !== undefined) svg.setCursor(cursor);
  addCrosshair(svg, { points, x, y, x0, x1, width, height, label, xLabel, xFormat, step });
  return svg;
}

function valueAt(points, at, step) {
  let index = 0;
  while (index + 1 < points.length && points[index + 1][0] <= at) index += 1;
  const next = points[index + 1];
  if (!step && next && next[0] - at < at - points[index][0]) return next;
  return step ? [Math.max(at, points[index][0]), points[index][1]] : points[index];
}

function addCrosshair(svg, c) {
  const rule = s("line", { class: "axis", y1: PAD.top, y2: c.height - PAD.bottom, visibility: "hidden" });
  const dot = s("circle", { class: "dot", r: 4.5, visibility: "hidden" });
  svg.append(rule, dot);
  let index = c.points.length - 1;
  const show = (event, point) => {
    rule.setAttribute("x1", c.x(point[0]));
    rule.setAttribute("x2", c.x(point[0]));
    dot.setAttribute("cx", c.x(point[0]));
    dot.setAttribute("cy", c.y(point[1]));
    rule.setAttribute("visibility", "visible");
    dot.setAttribute("visibility", "visible");
    tooltip(event, [`${c.label}: ${number(point[1], 3)}`, `${c.xLabel} ${c.xFormat(point[0])}`]);
  };
  const hide = (event) => {
    rule.setAttribute("visibility", "hidden");
    dot.setAttribute("visibility", "hidden");
    tooltip(event, null);
  };
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const inside = ((event.clientX - box.left) * c.width) / box.width;
    const share = (inside - PAD.left) / (c.width - PAD.left - PAD.right);
    const at = c.x0 + Math.min(1, Math.max(0, share)) * (c.x1 - c.x0);
    show(event, valueAt(c.points, at, c.step));
  });
  svg.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    index = Math.min(c.points.length - 1, Math.max(0, index + (event.key === "ArrowLeft" ? -1 : 1)));
    show(event, c.points[index]);
  });
  svg.addEventListener("pointerleave", hide);
  svg.addEventListener("blur", hide);
}
