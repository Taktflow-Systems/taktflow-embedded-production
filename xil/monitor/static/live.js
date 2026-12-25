// SPDX-License-Identifier: Apache-2.0
// A world running at wall-clock pace. The buttons are the profile's action space; nothing else changes anything.

import { h, card, getJson, number } from "./dom.js";
import { createRunView } from "./runview.js";

const SILENT_MS = 3000;

async function post(path, body) {
  try {
    const reply = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Xil-Console": "1" },
      body: JSON.stringify(body || {}) });
    return (await reply.json()).error || "";
  } catch {
    return "the console did not answer";
  }
}

function field(name, spec) {
  if (spec.choices) return h("select", { name }, spec.choices.map((c) => h("option", { value: JSON.stringify(c) }, String(c))));
  const step = spec.step || 1;
  const middle = spec.min + Math.round((spec.max - spec.min) / 2 / step) * step;
  return h("input", { name, type: "number", min: spec.min, max: spec.max, step, value: middle, required: true });
}

function actionForm(action, spec, say) {
  const fields = Object.entries(spec).map(([name, limits]) => [name, field(name, limits)]);
  const form = h("form", { class: "row" }, h("button", { type: "submit" }, action),
    fields.map(([name, input]) => h("label", null, name, input)));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const args = Object.fromEntries(fields.map(([name, input]) =>
      [name, input.tagName === "SELECT" ? JSON.parse(input.value) : Number(input.value)]));
    const error = await post("/api/live/stimulus", { action, args });
    say(error ? `⚠ ${action}: ${error}` : `${action} applied.`);
  });
  return form;
}

export function liveView(main) {
  const state = h("p", { role: "status" }, "Connecting…");
  const note = h("p", { class: "muted", role: "status" });
  const world = h("select");
  const start = h("button", { type: "button" }, "Start");
  const stop = h("button", { type: "button", disabled: true }, "Stop");
  const actions = h("div");
  const view = createRunView({ onSignals: () => connect() });
  const actionCard = card("Stimuli", actions);
  view.node.hidden = true;
  actionCard.hidden = true;
  main.append(card("Live world", h("div", { class: "row" }, h("label", null, "World", world), start, stop), state, note),
    actionCard, view.node);
  const say = (text) => {
    note.textContent = text;
  };
  start.addEventListener("click", async () => say((await post("/api/live/start", { world: world.value })) || "Starting…"));
  stop.addEventListener("click", async () => say((await post("/api/live/stop")) || "Stopped."));

  let source = null;
  let heard = performance.now();
  let shown = "";

  function show(live) {
    heard = performance.now();
    if (world.options.length !== live.worlds.length) {
      world.replaceChildren(...live.worlds.map((name) => h("option", { value: name }, name)));
    }
    const running = live.state === "running";
    start.disabled = !live.allowed || running || live.state === "starting";
    stop.disabled = !running;
    const end = live.view ? ` at ${number(live.view.end_us / 1e6)} s` : "";
    const words = { off: "No live world is running.", starting: "Starting…", running: `● Running ${live.world}${end}`,
      stopped: `■ Stopped ${live.world}${end}`, error: `⚠ The world failed: ${live.message}` };
    state.textContent = live.allowed ? words[live.state] : "The console is read-only: no live world can be started.";
    view.node.hidden = !live.view;
    actionCard.hidden = !running;
    const key = running ? JSON.stringify(live.actions) : "";
    if (key !== shown) {
      shown = key;
      actions.replaceChildren(...Object.entries(running ? live.actions : {}).map(([name, spec]) => actionForm(name, spec, say)));
    }
    if (!live.view) return;
    const added = view.render(live.view, live.state_names);
    view.seek(live.view.end_us);
    if (added) connect();
  }

  function connect() {
    source?.close();
    const query = view.signals().map((name) => `signal=${encodeURIComponent(name)}`).join("&");
    source = new EventSource(`/api/live/events?${query}`);
    source.onmessage = (event) => show(JSON.parse(event.data));
    source.onerror = () => {
      state.textContent = "⚠ Connection to the live world lost. What you see is old.";
    };
  }

  connect();
  const watch = setInterval(() => {
    if (performance.now() - heard > SILENT_MS) state.textContent = "⚠ Connection to the live world lost. What you see is old.";
  }, 1000);
  return {
    destroy() {
      source?.close();
      clearInterval(watch);
    },
    resize: () => view.redraw(),
  };
}
