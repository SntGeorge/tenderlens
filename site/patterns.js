// tenderlens demo, patterns page: counts without names from data/indicators.json (built from reports/patterns_summary.json by tenderlens.patterns).
// The texts are static (data-i18n, data-t); this script draws the small tables of lots by year, purchase type and buyer type.
(function () {
  "use strict";
  var A = window.TL;
  function table(caption, rows, label) {
    var keys = Object.keys(rows || {});
    if (!keys.length) { return ""; }
    var h = '<table class="pttable"><caption>' + A.esc(A.t(caption)) + "</caption><thead><tr><th scope=\"col\"></th><th scope=\"col\">" + A.esc(A.t("pt.col_lots")) + "</th></tr></thead><tbody>";
    keys.forEach(function (k) { h += '<tr><th scope="row">' + A.esc(label(k)) + "</th><td>" + A.esc(A.nf(rows[k], 0)) + "</td></tr>"; });
    return h + "</tbody></table>";
  }
  function render() {
    var data = A.state.data.indicators || { items: {} };
    A.each(".ptbreak", function (box) {
      var it = data.items[box.getAttribute("data-id")], h = "";
      if (!it) { box.innerHTML = ""; return; }
      if (!it.hits) { h += '<p class="note">' + A.esc(A.t("pt.none")) + "</p>"; }
      else if (it.chance && !it.chance.distinguishable) { h += '<p class="note">' + A.esc(A.t("pt.not_distinct")) + "</p>"; }
      else if (!it.breakdowns) { h += '<p class="note">' + A.esc(A.t("pt.small")) + "</p>"; }
      else {
        h += '<div class="ptgrid">' + table("pt.by_year", it.by_year, function (k) { return k; }) +
             table("pt.by_type", it.by_type, function (k) { var s = A.t("type." + k); return s === "type." + k ? k : s; }) +
             table("pt.by_group", it.by_group, function (k) { return A.t("x.b.group." + k); }) + "</div>";
      }
      box.innerHTML = h;
    });
    var f = A.state.data.findability, body = document.querySelector("#find-table tbody");
    if (f && body) {   // known answers of the synthetic data: planted, found, other hits per pattern (counts only)
      while (body.firstChild) { body.removeChild(body.firstChild); }
      Object.keys(f.items).forEach(function (pid) {
        var r = f.items[pid], tr = document.createElement("tr"), name = A.t("pt." + pid + ".name");
        [pid + " " + (name === "pt." + pid + ".name" ? "" : name), A.nf(r.planted, 0), A.nf(r.found, 0), A.nf(r.other_hits, 0)].forEach(function (v, i) {
          var c = document.createElement(i ? "td" : "th"); if (!i) { c.setAttribute("scope", "row"); } c.textContent = v; tr.appendChild(c);
        });
        body.appendChild(tr);
      });
    }
  }
  A.start({ data: ["summary", "release", "indicators", "findability"], render: render });
})();
