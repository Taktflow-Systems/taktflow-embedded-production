// SPDX-License-Identifier: Apache-2.0
// Replay of a stored run: play, pause, scrub. Every shown value was recorded or decoded by the server.

import { h, card, table, status, number, getJson, seconds } from "./dom.js";
import { createRunView } from "./runview.js";

const SPEEDS = [0.25, 0.5, 1, 2, 5, 10];
const PAGE = 100;

const startedAt = (run) => (run.started ? new Date(run.started * 1000).toLocaleString("en-GB") : run.run_id);

function runList(main, gone) {
  const holder = h("div");
  const only = h("input", { type: "checkbox", checked: true });
  const result = h("select", { "aria-label": "Result" }, h("option", { value: "" }, "every result"),
    ["fail", "inconclusive", "pass"].map((value) => h("option", { value }, value)));
  const newer = h("button", { type: "button" }, "← Newer");
  const older = h("button", { type: "button" }, "Older →");
  const shown = h("span", { class: "muted" });
  let offset = 0;
  let asked = 0;

  async function draw() {
    const mine = ++asked;
    const query = new URLSearchParams({ offset, limit: PAGE, status: result.value, kept: only.checked ? "1" : "0" });
    try {
      const runs = await getJson(`/api/runs?${query}`);
      if (gone() || mine !== asked) return;
      holder.replaceChildren(runTable(runs));
      shown.textContent = runs.length ? `runs ${offset + 1} to ${offset + runs.length}, newest first` : "";
      newer.disabled = offset === 0;
      older.disabled = runs.length < PAGE;
    } catch {
      holder.replaceChildren(h("p", { role: "alert" }, "⚠ The runs cannot be read."));
    }
  }

  const fromStart = () => {
    offset = 0;
    draw();
  };
  only.addEventListener("change", fromStart);
  result.addEventListener("change", fromStart);
  newer.addEventListener("click", () => {
    offset = Math.max(0, offset - PAGE);
    draw();
  });
  older.addEventListener("click", () => {
    offset += PAGE;
    draw();
  });
  main.append(card("Stored runs", h("div", { class: "row" }, h("label", null, only, "Only runs with a kept stream"),
    h("label", null, "Result ", result), newer, older, shown), holder));
  draw();
}

function runTable(runs) {
  return table([
    { label: "Run", cell: (r) => h("a", { href: `#replay/${encodeURIComponent(r.run_id)}` }, startedAt(r)) },
    { label: "Scenario", cell: (r) => r.name || r.scenario_id },
    { label: "World", cell: (r) => r.world },
    { label: "Result", cell: (r) => status(r.status) },
    { label: "Simulated", num: true, cell: (r) => `${number(r.simulated_s)} s` },
    { label: "Stream", cell: (r) => (r.kept ? "kept" : "not kept") },
  ], runs, "No stored run passes the filter.");
}

// A passing run in simulated time keeps no stream: its scenario gives the same run again.
function withoutStream(run) {
  return card("No stream kept", h("p", null, "This run cannot be replayed. Running its scenario again in its world repeats it."),
    h("h3", null, "Verdicts"), table([
      { label: "Result", cell: (v) => status(v.status) },
      { label: "Judge", cell: (v) => v.oracle },
      { label: "Message", cell: (v) => v.message },
    ], run.verdicts || [], "No verdict."),
    h("h3", null, "Scenario"), h("pre", { tabindex: "0" }, JSON.stringify(run.scenario, null, 2)));
}

function player(onTime) {
  const play = h("button", { type: "button" }, "▶ Play");
  const slider = h("input", { type: "range", class: "grow", min: 0, max: 0, step: 1000, value: 0, "aria-label": "Time in the run" });
  const clock = h("output", { class: "clock" });
  const speed = h("select", null, SPEEDS.map((v) => h("option", { value: v, selected: v === 1 }, `${v} ×`)));
  let frame = 0;
  let previous = 0;

  const show = () => {
    clock.textContent = `${seconds(Number(slider.value))} / ${seconds(Number(slider.max))}`;
    onTime(Number(slider.value));
  };
  const pause = () => {
    cancelAnimationFrame(frame);
    frame = 0;
    play.textContent = "▶ Play";
  };
  const tick = (now) => {
    const next = Number(slider.value) + (now - previous) * 1000 * Number(speed.value);
    if (now - previous >= 40) {
      previous = now;
      slider.value = Math.min(next, Number(slider.max));
      show();
    }
    if (next >= Number(slider.max)) return pause();
    frame = requestAnimationFrame(tick);
  };
  play.addEventListener("click", () => {
    if (frame) return pause();
    if (Number(slider.value) >= Number(slider.max)) slider.value = slider.min;
    play.textContent = "⏸ Pause";
    previous = performance.now();
    frame = requestAnimationFrame(tick);
  });
  slider.addEventListener("input", show);
  return {
    node: h("div", { class: "row" }, play, slider, clock, h("label", null, "Speed", speed)),
    pause,
    range(start, end) {
      slider.min = start;
      slider.max = end;
      show();
    },
    seek(time) {
      slider.value = time;
      show();
    },
  };
}

function summary(run) {
  return [
    h("p", null, status(run.status || "inconclusive"), ` ${run.name || run.scenario_id || ""} in world ${run.world || "?"}, run ${run.run_id}`),
    run.kept === false ? null : run.problems.map((text) => h("p", { role: "alert" }, `⚠ ${text}`)),
  ];
}

export function replayView(main, [runId]) {
  let controls = null;
  let view = null;
  let gone = false;

  async function loadRun() {
    const picker = h("p", null, h("a", { href: "#replay" }, "← All runs"));
    const head = h("div", null, h("p", { class: "muted" }, "Loading the run…"));
    controls = player((time) => view?.seek(time));
    view = createRunView({ onSeek: (t) => controls.seek(t), onSignals: () => fetchRun() });
    main.append(picker, card(null, head, controls.node), view.node);
    let first = true;

    async function fetchRun() {
      const query = view.signals().map((name) => `signal=${encodeURIComponent(name)}`).join("&");
      try {
        const run = await getJson(`/api/runs/${encodeURIComponent(runId)}?${query}`);
        if (gone) return;
        head.replaceChildren(...summary(run).flat());
        if (run.kept === false) {
          controls.node.hidden = true;
          view.node.replaceChildren(withoutStream(run));
          return;
        }
        const added = view.render(run.view, run.state_names);
        if (first) controls.range(run.view.start_us, run.view.end_us);
        else controls.seek(Number(controls.node.querySelector("input").value));
        first = false;
        if (added) fetchRun();
      } catch {
        head.replaceChildren(h("p", { role: "alert" }, "⚠ This run cannot be read from the store."));
      }
    }
    fetchRun();
  }

  if (runId) loadRun();
  else runList(main, () => gone);
  return {
    destroy() {
      gone = true;
      controls?.pause();
    },
    resize: () => view?.redraw(),
  };
}
