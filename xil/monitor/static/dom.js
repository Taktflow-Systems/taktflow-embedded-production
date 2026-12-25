// SPDX-License-Identifier: Apache-2.0
// Small DOM helpers. Text always goes in as text, never as markup.

const SVG = "http://www.w3.org/2000/svg";

function build(node, attributes, children) {
  for (const [name, value] of Object.entries(attributes || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

export const h = (tag, attributes, ...children) => build(document.createElement(tag), attributes, children);
export const s = (tag, attributes, ...children) => build(document.createElementNS(SVG, tag), attributes, children);

export const card = (title, ...children) => h("section", { class: "card" }, title && h("h2", null, title), ...children);
export const tile = (label, value) =>
  h("div", { class: "tile" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value));

export function table(columns, rows, empty = "Nothing yet.") {
  if (!rows.length) return h("p", { class: "muted" }, empty);
  const head = h("tr", null, columns.map((c) => h("th", { scope: "col", class: c.num ? "num" : null }, c.label)));
  const body = rows.map((row) => h("tr", null, columns.map((c) => h("td", { class: c.num ? "num" : null }, c.cell(row)))));
  return h("div", { class: "scroll", tabindex: "0" }, h("table", null, h("thead", null, head), h("tbody", null, body)));
}

export const WORDS = { pass: "pass", fail: "fail", inconclusive: "inconclusive", not_applicable: "not applicable" };
export const status = (value) => h("span", { class: `status status-${value}` }, WORDS[value] || String(value));

export function number(value, digits = 1) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "–";
  return value.toLocaleString("en-US", { maximumFractionDigits: digits });
}

export const seconds = (us) => `${(us / 1e6).toFixed(2)} s`;

export function age(value) {
  if (value === null || value === undefined) return "never";
  if (value < 90) return `${Math.round(value)} s`;
  if (value < 5400) return `${Math.round(value / 60)} min`;
  return `${(value / 3600).toFixed(1)} h`;
}

export function tooltip(event, lines) {
  const tip = document.getElementById("tip");
  if (!lines) {
    tip.hidden = true;
    return;
  }
  tip.replaceChildren(...lines.map((line) => h("div", null, line)));
  tip.hidden = false;
  const box = event.target.getBoundingClientRect();
  const x = event.clientX ?? box.right;
  const y = event.clientY ?? box.top;
  tip.style.left = `${Math.min(x + 12, window.innerWidth - tip.offsetWidth - 8)}px`;
  tip.style.top = `${Math.max(8, y - tip.offsetHeight - 10)}px`;
}

export const hover = (node, lines) => {
  for (const name of ["pointermove", "focus"]) node.addEventListener(name, (event) => tooltip(event, lines));
  for (const name of ["pointerleave", "blur"]) node.addEventListener(name, (event) => tooltip(event, null));
  return node;
};

export async function getJson(url) {
  const reply = await fetch(url);
  if (!reply.ok) throw new Error(`${url}: ${reply.status}`);
  return reply.json();
}
