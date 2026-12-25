// SPDX-License-Identifier: Apache-2.0
// Top view of the vehicle, drawn from recorded truth values only. What was not recorded is said, not guessed.

import { h, number } from "./dom.js";

// Truth keys of the vehicle plant; a plant without one of them shows it as not recorded.
const ROWS = [
  ["position_m", "Position", "m"], ["speed_mps", "Speed", "m/s"], ["speed", "Speed", ""], ["steer_deg", "Steering", "°"],
  ["brake_pct", "Brake", "%"], ["relay_closed", "Kill relay", ""], ["obstacle_m", "Obstacle distance", "m"],
];
const PIXELS_PER_M = 14;

export function valueAt(points, at) {
  if (!points?.length || points[0][0] > at) return undefined;
  let low = 0;
  let high = points.length - 1;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (points[mid][0] <= at) low = mid;
    else high = mid - 1;
  }
  return points[low][1];
}

function words(key, value, unit) {
  if (value === undefined) return "not recorded";
  if (key === "relay_closed") return value ? "closed (drive powered)" : "✕ open (no drive power)";
  return `${number(value, 2)} ${unit}`.trim();
}

function paint(canvas, now) {
  const style = getComputedStyle(document.documentElement);
  const color = (name) => style.getPropertyValue(name).trim();
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 600;
  const height = canvas.clientHeight || 190;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const g = canvas.getContext("2d");
  g.scale(ratio, ratio);
  const middle = height / 2;
  const car = { x: Math.min(150, width * 0.28), length: 84, width: 46 };
  road(g, color, width, middle, now.position_m);
  body(g, color, car, middle, now);
  if (now.obstacle_m !== undefined) obstacle(g, color, width, middle, car.x + car.length / 2, now.obstacle_m);
}

function road(g, color, width, middle, position) {
  g.fillStyle = color("--grid");
  g.fillRect(0, middle - 62, width, 124);
  g.strokeStyle = color("--muted");
  g.lineWidth = 2;
  g.setLineDash([18, 18]);
  g.lineDashOffset = ((position || 0) * PIXELS_PER_M) % 36;
  for (const y of [middle - 44, middle + 44]) {
    g.beginPath();
    g.moveTo(0, y);
    g.lineTo(width, y);
    g.stroke();
  }
  g.setLineDash([]);
}

function wheel(g, x, y, angle) {
  g.save();
  g.translate(x, y);
  g.rotate((angle * Math.PI) / 180);
  g.fillRect(-10, -4, 20, 8);
  g.restore();
}

function body(g, color, car, middle, now) {
  const left = car.x - car.length / 2;
  g.fillStyle = color("--ink");
  for (const side of [-1, 1]) {
    wheel(g, left + 16, middle + side * (car.width / 2 + 3), 0);
    wheel(g, left + car.length - 16, middle + side * (car.width / 2 + 3), now.steer_deg || 0);
  }
  g.fillStyle = color("--series");
  g.beginPath();
  g.roundRect(left, middle - car.width / 2, car.length, car.width, 10);
  g.fill();
  g.fillStyle = color("--surface");
  g.fillRect(left + car.length - 30, middle - car.width / 2 + 6, 12, car.width - 12);
  g.font = "600 12px system-ui, sans-serif";
  g.textAlign = "left";
  if (now.brake_pct > 0) {
    g.fillStyle = color("--critical");
    g.fillRect(left - 7, middle - car.width / 2, 5, car.width);
    g.fillStyle = color("--ink");
    g.fillText("BRAKE", left - 14, middle - car.width / 2 - 16);
  }
  if (now.relay_closed === 0) {
    g.fillStyle = color("--ink");
    g.fillText("✕ RELAY OPEN", left - 14, middle + car.width / 2 + 26);
  }
}

function obstacle(g, color, width, middle, front, distance) {
  const x = front + distance * PIXELS_PER_M;
  const shown = Math.min(x, width - 16);
  g.fillStyle = color("--serious");
  if (x <= width - 16) g.fillRect(shown, middle - 30, 12, 60);
  g.fillStyle = color("--ink");
  g.textAlign = "right";
  g.font = "600 12px system-ui, sans-serif";
  g.fillText(x > width - 16 ? `obstacle ${number(distance)} m →` : `obstacle ${number(distance)} m`, width - 8, middle - 40);
}

export function createScene() {
  const canvas = h("canvas", { role: "img", "aria-label": "Top view of the vehicle" });
  const readout = h("div", { class: "tiles" });
  const node = h("div", null, canvas, readout);
  let now = {};

  return {
    node,
    show(truth, at) {
      const keys = Object.keys(truth);
      const known = ROWS.filter(([key]) => keys.includes(key));
      now = Object.fromEntries(keys.map((key) => [key, valueAt(truth[key], at)]));
      const others = keys.filter((key) => !ROWS.some(([name]) => name === key));
      const rows = [...ROWS.filter((row) => known.includes(row)), ...others.map((key) => [key, key, ""])];
      const shown = new Set(known.map((row) => row[1]));
      const missing = [...new Set(ROWS.filter((row) => !shown.has(row[1])).map((row) => row[1].toLowerCase()))];
      readout.replaceChildren(...rows.map(([key, label, unit]) => h("div", { class: "tile" },
        h("div", { class: "label" }, label), h("div", null, words(key, now[key], unit)))));
      if (missing.length) readout.append(h("p", { class: "muted" }, `Not recorded: ${missing.join(", ")}.`));
      paint(canvas, now);
    },
    redraw: () => paint(canvas, now),
  };
}
