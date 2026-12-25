// SPDX-License-Identifier: Apache-2.0
// One page with views; the campaign stream is always open so that lost or old data is said at once.

import { campaignView } from "./campaign.js";
import { coverageView } from "./coverage.js";
import { findingsView } from "./findings.js";
import { replayView } from "./replay.js";
import { liveView } from "./live.js";
import { age, tooltip } from "./dom.js";

const VIEWS = { campaign: campaignView, coverage: coverageView, findings: findingsView, replay: replayView, live: liveView };
const FROM_CAMPAIGN = new Set(["campaign", "coverage", "findings"]);
const SILENT_MS = 5000;

const main = document.getElementById("main");
const banner = document.getElementById("banner");
let current = null;
let name = "";
let campaign = null;
let heard = performance.now();
let lost = false;

function showBanner() {
  let text = "";
  if (lost || performance.now() - heard > SILENT_MS) {
    text = "⚠ Connection to the console lost. What you see is old.";
  } else if (campaign && FROM_CAMPAIGN.has(name)) {
    if (!campaign.present) text = "⚠ No campaign status in the state folder yet.";
    else if (campaign.status?.state === "failed") text = "⚠ The campaign failed; it does not run any more.";
    else if (campaign.stale) text = `⚠ Old data: the last status is ${age(campaign.age_s)} old.`;
  }
  if (banner.textContent !== text) banner.textContent = text;
  banner.hidden = !text;
  main.classList.toggle("old", Boolean(text) && FROM_CAMPAIGN.has(name) && Boolean(campaign?.present));
}

function route() {
  const [first, ...rest] = location.hash.slice(1).split("/");
  const next = VIEWS[first] ? first : "campaign";
  current?.destroy?.();
  tooltip({ target: main }, null);
  name = next;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === `#${next}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  main.replaceChildren();
  current = VIEWS[next](main, rest.map(decodeURIComponent));
  if (campaign) current.update?.(campaign);
  showBanner();
}

const events = new EventSource("/api/events");
events.onmessage = (event) => {
  campaign = JSON.parse(event.data);
  heard = performance.now();
  lost = false;
  current?.update?.(campaign);
  showBanner();
};
events.onerror = () => {
  lost = true;
  showBanner();
};
setInterval(showBanner, 1000);
window.addEventListener("hashchange", () => {
  route();
  main.focus();
});
window.addEventListener("resize", () => current?.resize?.());
route();
