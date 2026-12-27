/** A ticket drawn as a shipping label, with a real Code 39 barcode of its number. */

import { esc } from "./dom.js";

// Code 39: nine stripes per character (bar, gap, bar, ...), "w" = wide. Only what "VL-1234" needs.
const CODE39 = {
  0: "nnnwwnwnn", 1: "wnnwnnnnw", 2: "nnwwnnnnw", 3: "wnwwnnnnn", 4: "nnnwwnnnw",
  5: "wnnwwnnnn", 6: "nnwwwnnnn", 7: "nnnwnnwnw", 8: "wnnwnnwnn", 9: "nnwwnnwnn",
  V: "nwwnnnnnw", L: "nnwnnnnww", "-": "nwnnnnwnw", "*": "nwnnwnwnn",
};

export function barcode(text) {
  let x = 0;
  let bars = "";
  for (const char of `*${text}*`) {
    [...(CODE39[char] ?? "")].forEach((stripe, i) => {
      const width = stripe === "w" ? 3 : 1;
      if (i % 2 === 0) bars += `M${x} 0h${width}v10h-${width}z`;
      x += width;
    });
    x += 1; // gap between characters
  }
  return `<svg class="barcode" viewBox="0 0 ${x - 1} 10" preserveAspectRatio="none" aria-hidden="true"><path d="${bars}"/></svg>`;
}

const date = (iso) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

export function label(t) {
  const sla = t.sla?.resolution
    ? `<div><dt>First response</dt><dd>${esc(t.sla.first_response)}</dd></div><div><dt>Fixed within</dt><dd>${esc(t.sla.resolution)}</dd></div>`
    : `<div><dt>Raised</dt><dd>${esc(date(t.created_at))}</dd></div><div><dt>Status</dt><dd>${esc(t.status)}</dd></div>`;
  return `<article class="label">
      <header><span class="prio ${esc(t.priority.toLowerCase())}">${esc(t.priority)}</span>
        <div><b class="ticket-id">${esc(t.id)}</b><span>${esc(t.category)}${t.sample ? ", sample" : ""}</span></div></header>
      <h3>${esc(t.title)}</h3>
      <p>${esc(t.description)}</p>
      <dl>${sla}</dl>
      ${barcode(t.id)}
    </article>`;
}
