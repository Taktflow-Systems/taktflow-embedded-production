// SPDX-License-Identifier: Apache-2.0
// Findings: the list, and for one finding the scenario, the evidence, the command and the replay.

import { h, card, table, getJson, number, status, seconds } from "./dom.js";

const firstSeen = (f) => [f.found && new Date(f.found).toLocaleString("en-GB"), f.first_run && `run ${f.first_run}`]
  .filter(Boolean).join(", ") || "–";
const classOf = (f) => String(f.class || f.kind || "–").replace("_", " ");

function list(findings) {
  return card(`Findings (${findings.length})`, table([
    { label: "Signature", cell: (f) => h("a", { href: `#findings/${encodeURIComponent(f.key)}` }, f.signature || f.key) },
    { label: "Requirement", cell: (f) => f.requirement || "–" },
    { label: "Count", num: true, cell: (f) => number(f.count, 0) },
    { label: "First seen", cell: firstSeen },
    { label: "Class", cell: classOf },
  ], findings, "No finding yet."));
}

function copyButton(text) {
  const button = h("button", { type: "button" }, "Copy command");
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Copied";
    } catch {
      button.textContent = "Select the text to copy it";
    }
  });
  return button;
}

function evidence(f) {
  const rows = f.verdicts || [];
  if (!rows.length) {
    return [h("p", null, f.message || "No message."),
      h("p", { class: "muted" }, "No kept run of this finding holds more evidence.")];
  }
  return rows.map((v) => h("div", null,
    h("p", null, status(v.status), ` ${v.oracle} at ${seconds(v.t_us)}: ${v.message}`),
    v.evidence && Object.keys(v.evidence).length ? h("pre", { tabindex: "0" }, JSON.stringify(v.evidence, null, 2)) : null));
}

function detail(f) {
  const facts = [["Requirement", f.requirement || "–"], ["Class", classOf(f)], ["Count", number(f.count, 0)],
    ["First seen", firstSeen(f)], ["World", f.world || "–"],
    ["Shrunk", f.shrunk === undefined ? "–" : f.shrunk ? `yes, ${f.steps} steps` : `not finished, ${f.steps} steps`]];
  return h("div", null,
    h("p", null, h("a", { href: "#findings" }, "← All findings")),
    card(f.signature || f.key,
      h("table", null, h("tbody", null, facts.map(([k, v]) => h("tr", null, h("th", { scope: "row" }, k), h("td", null, v))))),
      h("h3", null, "Reproduce"), h("pre", { tabindex: "0" }, f.command), copyButton(f.command),
      h("h3", null, "Replay"), f.run_id
        ? h("p", null, h("a", { href: `#replay/${encodeURIComponent(f.run_id)}` }, "Replay the recorded run"))
        : h("p", { class: "muted" }, "No kept run of this finding is in the store.")),
    card("Verdict evidence", evidence(f)),
    h("div", { class: "grid" },
      card("Shrunk scenario", h("pre", { tabindex: "0" }, f.scenario || "not written")),
      card("Original scenario", h("pre", { tabindex: "0" }, f.original || "not written"))));
}

export function findingsView(main, [key]) {
  const holder = h("div", null, h("p", { class: "muted" }, "Loading…"));
  main.append(holder);
  let drawn = "";

  async function load() {
    try {
      const data = await getJson(key ? `/api/findings/${encodeURIComponent(key)}` : "/api/findings");
      const text = JSON.stringify(data);
      if (text === drawn) return;
      drawn = text;
      holder.replaceChildren(key ? detail(data) : list(data));
    } catch (error) {
      if (String(error).includes("404")) holder.replaceChildren(card("Finding not found", h("a", { href: "#findings" }, "All findings")));
    }
  }

  load();
  const timer = setInterval(load, 4000);
  return { destroy: () => clearInterval(timer) };
}
