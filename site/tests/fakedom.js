// A minimal document for the node tests (no jsdom: the site has no runtime dependency and the tests add none): elements with children, attributes, text and click handlers,
// and dump(), a line-based text rendering of a tree that is easy to read in a snapshot file.
"use strict";
function fakeDoc() {
  function el(tag) {
    const n = { tag, children: [], attrs: {}, text: "", listeners: {}, parent: null };
    n.appendChild = c => { c.parent = n; n.children.push(c); return c; };
    n.removeChild = c => { n.children.splice(n.children.indexOf(c), 1); return c; };
    Object.defineProperty(n, "firstChild", { get: () => n.children[0] || null });
    n.setAttribute = (k, v) => { n.attrs[k] = String(v); };
    n.getAttribute = k => (k in n.attrs ? n.attrs[k] : null);
    n.removeAttribute = k => { delete n.attrs[k]; };
    n.addEventListener = (e, f) => { n.listeners[e] = f; };
    Object.defineProperty(n, "textContent", { get: () => n.text, set: v => { n.text = String(v); n.children = []; } });
    return n;
  }
  return { createElement: el, createElementNS: (ns, tag) => el(tag) };
}
const find = (n, tag) => (n.tag === tag ? [n] : []).concat(...n.children.map(c => find(c, tag)));
const cls = n => (n.attrs.class || "").split(/\s+/);

function inline(n) {
  if (n.tag === "a") { return "[" + n.text + "](" + (n.attrs.href || "") + ")"; }
  if (cls(n).includes("mask")) { return "(" + n.text + ")"; }
  if (n.tag === "button") { return "<" + n.text + ">"; }
  return n.text + n.children.map(inline).join("");
}
function dump(n, depth = 0, lines = []) {
  const pad = "  ".repeat(depth);
  if (n.tag === "svg") {
    lines.push(pad + "[chart] " + (n.attrs["aria-label"] || ""));
    find(n, "g").forEach(g => lines.push(pad + "  bar " + g.children[0].text));
    return lines;
  }
  if (n.tag === "tr") { lines.push(pad + "| " + n.children.map(inline).join(" | ") + " |"); return lines; }
  if (["h2", "h3", "h4"].includes(n.tag)) { lines.push(pad + (n.tag === "h2" ? "# " : n.tag === "h3" ? "## " : "### ") + inline(n)); return lines; }
  if (["p", "dt"].includes(n.tag)) { lines.push(pad + inline(n)); return lines; }
  if (n.tag === "dd") { lines.push(pad + "  " + inline(n)); return lines; }
  if (n.tag === "button" || n.tag === "a") { lines.push(pad + inline(n)); return lines; }
  if (n.tag === "div" && cls(n).includes("lot")) { lines.push(pad + "-- lot" + (cls(n).includes("hl") ? " (highlighted)" : "") + " --"); }
  n.children.forEach(c => dump(c, n.tag === "div" || n.tag === "table" || n.tag === "thead" || n.tag === "tbody" || n.tag === "dl" ? depth : depth, lines));
  return lines;
}
module.exports = { fakeDoc, find, dump, inline };
