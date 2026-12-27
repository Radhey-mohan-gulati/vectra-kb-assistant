/** Small DOM helpers. Every value from the server or the user goes through esc() before it becomes HTML. */

export const $ = (selector, root = document) => root.querySelector(selector);

const ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ENTITIES[c]);

const path = (d) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
export const ICON = {
  send: path("M12 19V5M5 12l7-7 7 7"),
  sun: path("M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.500 1.500M17.500 17.500 19 19M5 19l1.500-1.500M17.500 6.500 19 5"),
  moon: path("M20 13A8 8 0 1 1 11 4a6.500 6.500 0 0 0 9 9Z"),
  lock: path("M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3"),
  alert: path("M12 4 2.500 20h19zM12 10v4M12 17v.1"),
};

function inline(text) {
  return text
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\bhttps?:\/\/[^\s<]+[^\s<.,;:!?)]/g, (url) => `<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`);
}

function table(lines) {
  const cells = (line) => line.replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
  const [head, , ...rows] = lines;
  const row = (tag, line) => `<tr>${cells(line).map((c) => `<${tag}>${c}</${tag}>`).join("")}</tr>`;
  return `<div class="table-wrap"><table><thead>${row("th", head)}</thead><tbody>${rows.map((r) => row("td", r)).join("")}</tbody></table></div>`;
}

/** A tiny, safe Markdown reader: paragraphs, lists, tables, bold, code and links. Escapes first. */
export function markdown(text) {
  const blocks = [];
  for (const raw of esc(text).split(/\r?\n/)) {
    const line = raw.trim();
    const item = line.match(/^(?:(\d+)[.)]|[-*•])\s+(.*)$/);
    const type = !line ? null : line.startsWith("|") ? "table" : item ? (item[1] ? "ol" : "ul") : "p";
    const last = blocks.at(-1);
    if (type && type !== "p" && last?.type === type) last.lines.push(item ? item[2] : line);
    else blocks.push({ type, lines: [item ? item[2] : line] });
  }
  return blocks.filter((b) => b.type).map(({ type, lines }) => {
    if (type === "p") return `<p>${inline(lines[0].replace(/^#+\s+/, ""))}</p>`;
    if (type === "table" && lines.length > 2) return table(lines);
    if (type === "table") return `<p>${inline(lines.join(" "))}</p>`;
    return `<${type}>${lines.map((l) => `<li>${inline(l)}</li>`).join("")}</${type}>`;
  }).join("");
}
