// Landing counters: count up once from 0 to the figures of data/summary.json and data/indicators.json (the page already shows the final
// figures without JavaScript, rendered by tenderlens.site_static). prefers-reduced-motion: no counting, the final figures stay.
(function () {
  "use strict";
  var RM = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var nums = document.querySelectorAll(".lstat .num[data-num]");
  if (RM || !nums.length) { return; }
  function value(path) {
    var v = window.TL && window.TL.state.data;
    path.split(".").forEach(function (p) { v = v == null ? null : v[p]; });
    return typeof v === "number" ? v : null;
  }
  function fmt(v, f) {
    var A = window.TL;
    return f === "pct1" ? A.nf(v, 1) + "%" : A.nf(Math.round(v), 0);
  }
  var tries = 0;
  (function wait() {   // the data files arrive through TL.start (app.js); wait for them, at most about 5 seconds
    if (!(window.TL && window.TL.state.data.summary && window.TL.state.strings["land.s1"])) {
      if (tries++ < 300) { window.requestAnimationFrame(wait); }
      return;
    }
    var t0 = performance.now(), D = 1400;
    Array.prototype.forEach.call(nums, function (n) {
      var to = value(n.getAttribute("data-num")), f = n.getAttribute("data-f");
      if (to == null) { return; }
      var shown = -1;
      (function step(t) {   // about 15 updates a second: the figures still roll, the page does far less layout work
        var k = Math.min(1, (t - t0) / D), e = 1 - Math.pow(1 - k, 3), s = Math.floor(k * D / 66);
        if (s !== shown || k >= 1) { shown = s; n.textContent = k < 1 ? fmt(to * e, f) : window.TL.fill(n.getAttribute("data-t")); }
        if (k < 1) { window.requestAnimationFrame(step); }
      })(performance.now());
    });
  })();
})();
