// SPDX-License-Identifier: Apache-2.0
// Is the campaign running, how fast, and does it still find new behaviour.

import { h, card, tile, table, status, number, age } from "./dom.js";
import { lineChart } from "./chart.js";

const OUTCOMES = ["pass", "fail", "inconclusive", "not_applicable", "unconfirmed", "engine"];
const EXTRA_WORDS = { unconfirmed: "unconfirmed failure", engine: "engine failure" };

// Short campaigns need the seconds, campaigns over days need the date.
function clockFor(points) {
  const span = points.length ? points.at(-1)[0] - points[0][0] : 0;
  const form = span > 86400 ? { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }
    : { hour: "2-digit", minute: "2-digit", second: span < 600 ? "2-digit" : undefined };
  return (seconds) => new Date(seconds * 1000).toLocaleString("en-GB", form);
}

function series(history, key) {
  return history
    .map((row) => [Date.parse(row.updated) / 1000, row[key]])
    .filter(([x, y]) => Number.isFinite(x) && typeof y === "number");
}

function tiles(c) {
  const st = c.status;
  return h("div", { class: "tiles" },
    tile("State", st.state || "unknown"),
    tile("Status age", h("span", { "data-age": true }, age(c.age_s))),
    tile("Runs", number(st.runs, 0)),
    tile("Runs per minute", number(st.runs_per_minute)),
    tile("Simulated time", `${number(st.simulated_hours, 2)} h`),
    tile("Speed", `${number(st.speed)} × real`),
    tile("Features", number(c.features, 0)),
    tile("Findings", number(c.findings, 0)),
    tile("Corpus", number(c.corpus, 0)));
}

function outcomes(counts = {}) {
  const rows = OUTCOMES.filter((key) => key in counts);
  return card("Outcomes", table([
    { label: "Outcome", cell: (key) => EXTRA_WORDS[key] || status(key) },
    { label: "Runs", num: true, cell: (key) => number(counts[key], 0) },
  ], rows, "No run has finished."));
}

function workers(list) {
  const rows = Array.isArray(list) ? list : [];
  return card("Workers", table([
    { label: "Worker", num: true, cell: (w) => w.id },
    { label: "CPU", num: true, cell: (w) => w.cpu },
    { label: "State", cell: (w) => w.state },
    { label: "Scenario", cell: (w) => w.scenario || "–" },
    { label: "For", num: true, cell: (w) => (w.scenario ? `${number(w.since_s)} s` : "–") },
    { label: "Runs", num: true, cell: (w) => number(w.runs, 0) },
  ], rows, "No worker is listed."));
}

function growth(title, history, key, label) {
  const holder = h("div");
  const node = card(title, holder);
  const points = series(history, key);
  const draw = () => holder.replaceChildren(lineChart({
    points, label, width: Math.max(280, holder.clientWidth || 500), height: 180,
    xLabel: "at", xFormat: clockFor(points), step: true,
  }));
  return { node, draw };
}

export function campaignView(main) {
  const holder = h("div");
  main.append(holder);
  let drawn = "";
  let charts = [];
  let last = null;

  function render(c) {
    if (!c.present) {
      holder.replaceChildren(card("No campaign yet", h("p", { class: "muted" }, c.folder_exists
        ? "The state folder has no status.json. It appears when a campaign writes its first status."
        : "The state folder does not exist yet.")));
      return;
    }
    charts = [growth("Coverage over time", c.history, "features", "features seen"),
      growth("Findings over time", c.history, "findings", "findings")];
    const head = h("div", null,
      c.status.state === "failed" && h("p", { role: "alert" }, `⚠ The campaign failed: ${c.status.error || "no reason given"}`),
      h("p", { class: "muted" }, `World ${c.status.world || "unknown"}, seed ${c.status.seed ?? "–"}`));
    holder.replaceChildren(head, tiles(c), h("div", { class: "grid" }, charts.map((chart) => chart.node)),
      h("div", { class: "grid" }, outcomes(c.status.counts), workers(c.status.workers)));
    charts.forEach((chart) => chart.draw());
  }

  return {
    update(c) {
      last = c;
      const key = JSON.stringify([c.present, c.status, c.history.length, c.findings, c.features, c.corpus]);
      if (key !== drawn) {
        drawn = key;
        render(c);
      }
      for (const node of holder.querySelectorAll("[data-age]")) node.textContent = age(c.age_s);
    },
    resize() {
      if (last?.present) charts.forEach((chart) => chart.draw());
    },
  };
}
