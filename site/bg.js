// Landing background: water seen from above, drawn as a grid of dots. Ripples start at random points (and where the visitor clicks) and spread
// slowly; a second, faint dot picture (bg-dots.json) sits in the lower right corner and shows only where a ripple passes over it.
// Calm by design: prefers-reduced-motion gives one still frame, a hidden tab or a landing scrolled out of view pauses the loop, phones draw fewer
// dots at a lower frame rate. No dependency, no request to another domain.
(function () {
  "use strict";
  var host = document.getElementById("landing"), cv = document.getElementById("bg");
  if (!host || !cv || !cv.getContext) { return; }
  var cx = cv.getContext("2d");
  var RM = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var mobile = window.matchMedia && window.matchMedia("(max-width: 720px)").matches;
  var GAP = mobile ? 16 : 13, FRAME_MS = mobile ? 40 : 28;
  var W = 0, H = 0, cols = 0, rows = 0, pic = null, P = null, S = [], nextAt = 0, last = 0, visible = true, onScreen = true, looping = false;

  function size() {
    var dpr = Math.min(window.devicePixelRatio || 1, mobile ? 1 : 1.5);
    W = host.clientWidth; H = host.clientHeight;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    cx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cols = Math.ceil(W / GAP) + 1; rows = Math.ceil(H / GAP) + 1;
    place();
  }
  function place() {
    if (!P) { return; }
    var hh = Math.min(H * 0.34, W * 0.42), cell = hh / P.h, ww = cell * P.w;
    pic = { cell: cell, ox: W - ww * 0.82, oy: H - hh * 0.97, w: ww, h: hh };
  }
  function spawn(t, x, y, strong) {
    S.push({ x: x == null ? Math.random() * W : x, y: y == null ? Math.random() * H : y, t0: t, life: strong ? 16000 : 13000 + Math.random() * 6000,
             amp: strong ? 1 : 0.55 + Math.random() * 0.45, sp: 0.018 + Math.random() * 0.01 });
  }
  function field(x, y, t) {   // height of the water at (x, y): the sum of the ripple rings that reach the point
    var v = 0;
    for (var i = 0; i < S.length; i++) {
      var s = S[i], age = t - s.t0;
      if (age < 0) { continue; }
      var dx = x - s.x, dy = y - s.y, r = Math.sqrt(dx * dx + dy * dy), d = r - age * s.sp;
      if (d > 60 || d < -320) { continue; }
      var env = Math.exp(-((d + 40) * (d + 40)) / 16200), fade = Math.max(0, 1 - age / s.life);
      v += Math.sin(d * 0.06) * env * fade * s.amp / (1 + r * 0.0025);
    }
    return v;
  }
  function reaches(t) {   // does any ripple ring overlap the picture's box at time t? Most frames it does not, and the picture is skipped
    var x0 = pic.ox, y0 = pic.oy, x1 = pic.ox + pic.w, y1 = pic.oy + pic.h;
    for (var i = 0; i < S.length; i++) {
      var s = S[i], R = (t - s.t0) * s.sp;
      var nx = Math.max(x0 - s.x, 0, s.x - x1), ny = Math.max(y0 - s.y, 0, s.y - y1), near = Math.sqrt(nx * nx + ny * ny);
      var fx = Math.max(Math.abs(s.x - x0), Math.abs(s.x - x1)), fy = Math.max(Math.abs(s.y - y0), Math.abs(s.y - y1)), far = Math.sqrt(fx * fx + fy * fy);
      if (R + 320 >= near && R - 60 <= far) { return true; }
    }
    return false;
  }
  function drift(x, y, t) { return 0.5 + 0.5 * Math.sin(x * 0.004 + t * 0.00007) * Math.sin(y * 0.005 - t * 0.00005); }

  var BUCKETS = 12, spent = 0, frames = 0;
  function frame(t) {
    var t1 = performance.now();
    if (!RM && t > nextAt) { spawn(t); nextAt = t + (mobile ? 3600 : 2000) + Math.random() * 1500; }
    for (var k = S.length - 1; k >= 0; k--) { if (t - S[k].t0 > S[k].life) { S.splice(k, 1); } }
    cx.clearRect(0, 0, W, H);   // the dark water and its glow are the landing's CSS background
    // dots are grouped by brightness and each group is filled at once: a dozen fill calls per frame instead of one per dot
    var paths = [], q, b, lit, a, r, x, y, i, j;
    for (q = 0; q < BUCKETS; q++) { paths.push([]); }
    for (j = 0; j < rows; j++) {
      y = j * GAP;
      for (i = 0; i < cols; i++) {
        x = i * GAP; lit = S.length ? Math.max(0, field(x, y, t)) : 0; b = drift(x, y, t);
        r = 0.9 + 0.6 * b + 2.0 * lit;
        q = Math.min(BUCKETS - 1, Math.floor((0.09 * b + 0.75 * lit) / 0.78 * BUCKETS));
        paths[q].push(x - r / 2, y - r / 2, r);
      }
    }
    for (q = 0; q < BUCKETS; q++) {
      var L = paths[q]; if (!L.length) { continue; }
      lit = Math.max(0, (q + 0.5) / BUCKETS * 0.78 - 0.09) / 0.75; a = Math.min(0.85, 0.07 + (q + 0.5) / BUCKETS * 0.78);
      cx.fillStyle = "rgba(" + (150 + Math.round(90 * lit)) + "," + (18 + Math.round(25 * lit)) + ",34," + a.toFixed(3) + ")";
      cx.beginPath();
      for (i = 0; i < L.length; i += 3) { cx.rect(L[i], L[i + 1], L[i + 2], L[i + 2]); }
      cx.fill();
    }
    if (pic && S.length && reaches(t)) {   // the faint picture: almost invisible, it lights up only under a passing ripple
      var c = pic.cell, P2 = [];
      for (q = 0; q < BUCKETS; q++) { P2.push([]); }
      for (var n = 0; n < P.p.length; n++) {
        var p = P.p[n], px = pic.ox + p[0] * c + c / 2, py = pic.oy + p[1] * c + c / 2;
        if (px > W + 4 || py > H + 4) { continue; }
        var al = (0.03 + 0.38 * Math.max(0, field(px, py, t))) * (0.35 + 0.65 * p[2]);
        if (al < 0.012) { continue; }
        P2[Math.min(BUCKETS - 1, Math.floor(al / 0.41 * BUCKETS))].push(px, py, c * (0.14 + p[2] * 0.36));
      }
      for (q = 0; q < BUCKETS; q++) {
        var M = P2[q]; if (!M.length) { continue; }
        cx.fillStyle = "rgba(190,40,55," + ((q + 0.5) / BUCKETS * 0.41).toFixed(3) + ")";
        cx.beginPath();
        for (i = 0; i < M.length; i += 3) { cx.moveTo(M[i] + M[i + 2], M[i + 1]); cx.arc(M[i], M[i + 1], M[i + 2], 0, 6.283); }
        cx.fill();
      }
    }
    // a slow device gets fewer dots and fewer frames, once, instead of long frames
    spent += performance.now() - t1; frames++;
    if (frames === 20) {
      if (spent / frames > 14 && GAP < 22) { GAP += 4; FRAME_MS = Math.max(FRAME_MS, 50); size(); }
      spent = 0; frames = 0;
    }
  }
  function loop(t) {
    if (!visible || !onScreen) { looping = false; return; }
    if (t - last > FRAME_MS) { frame(t); last = t; }
    window.requestAnimationFrame(loop);
  }
  function resume() { if (!RM && visible && onScreen && !looping) { looping = true; window.requestAnimationFrame(loop); } }

  function begin() {
    size();
    window.addEventListener("resize", function () { size(); if (RM) { still(); } });
    if (RM) { still(); return; }
    host.addEventListener("pointerdown", function (e) {
      if (e.target.closest && e.target.closest("a, button")) { return; }
      var r = host.getBoundingClientRect();
      spawn(performance.now(), e.clientX - r.left, e.clientY - r.top, true);
    });
    document.addEventListener("visibilitychange", function () { visible = !document.hidden; resume(); });
    if ("IntersectionObserver" in window) {
      new IntersectionObserver(function (es) { onScreen = es[0].isIntersecting; resume(); }).observe(host);
    }
    var t0 = performance.now();
    spawn(t0, W * 0.78, H * 0.8, true); spawn(t0 - 4000, W * 0.3, H * 0.4);
    frame(t0);
    var go = function () { window.setTimeout(resume, 600); };   // the motion starts once the page has loaded and settled
    if (document.readyState === "complete") { go(); } else { window.addEventListener("load", go, { once: true }); }
  }
  function still() {   // reduced motion: one frame with two fixed ripples, nothing moves
    var t0 = 100000;
    S = []; spawn(t0 - 9000, W * 0.78, H * 0.8, true); spawn(t0 - 6000, W * 0.3, H * 0.4, true);
    frame(t0);
  }
  fetch("bg-dots.json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; })
    .then(function (d) { if (d && d.p && d.w && d.h) { P = d; } begin(); });
})();
