// Shared by every page: language (config, i18n/<lang>.json, switcher, ?lang= + localStorage), {path|format} templates, plural forms.
// Pages call TL.start({ data: [names under data/], render: fn }); render runs after every language change.
(function () {
  "use strict";
  var LANGS = ["en", "ru"];   // add a language: i18n/<lang>.json, a button in the pages and its locale below
  var LOCALE = { en: "en-US", ru: "ru-RU" };
  var state = { data: {}, strings: {}, lang: "en", cache: {}, config: { default_language: "en" } };

  function store(op, key, val) { try { return op === "get" ? window.localStorage.getItem(key) : window.localStorage.setItem(key, val); } catch (e) { return null; } }
  function nf(v, d) { return Number(v).toLocaleString(LOCALE[state.lang], { minimumFractionDigits: d, maximumFractionDigits: d }); }
  var FMT = {
    int: function (v) { return nf(v, 0); },
    pct1: function (v) { return nf(v, 1) + "%"; },
    dec1: function (v) { return nf(v, 1); },
    dec2: function (v) { return nf(v, 2); },
    date: function (v) {
      var d = new Date(v + "T00:00:00Z");
      return isNaN(d) ? v : d.toLocaleDateString(LOCALE[state.lang], { year: "numeric", month: "long", day: "numeric", timeZone: "UTC" });
    }
  };
  function lookup(path, params) {
    if (params && Object.prototype.hasOwnProperty.call(params, path)) { return params[path]; }
    var p = path.split("."), v = state.data[p[0]];
    for (var i = 1; v != null && i < p.length; i++) { v = v[p[i]]; }
    return v;
  }
  // plural word for a number: strings "plural.<base>.<category>", category from Intl.PluralRules (en: one/other; ru: one/few/many/other)
  function plural(base, n) {
    var cat = new Intl.PluralRules(LOCALE[state.lang]).select(Number(n)), s = state.strings;
    var w = s["plural." + base + "." + cat];
    return w != null ? w : (s["plural." + base + ".other"] || "");
  }
  // Text that goes into innerHTML: the template (our own i18n string) keeps its markup, but every value that comes from the data files or from the
  // caller is escaped. Plain text (textContent) uses t(), which does not escape.
  function esc(v) { return String(v).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function fill(str, params, html) {
    var q = html ? esc : String;
    return str.replace(/\{([^}|]+)(?:\|([\w:]+))?\}/g, function (m, path, f, offset, whole) {
      var v = lookup(path, params);
      if (v == null) { return m; }
      if (!f) { return q(v); }
      if (f.indexOf("plural:") === 0) { return plural(f.slice(7), v); }
      var out = FMT[f](v);
      // a localised date may already end with a full stop: the sentence's own full stop must not double it
      return q((f === "date" && out.slice(-1) === "." && whole.charAt(offset + m.length) === ".") ? out.slice(0, -1) : out);
    });
  }
  function t(key, params) { var s = state.strings[key]; return s == null ? key : fill(s, params); }
  function th(key, params) { var s = state.strings[key]; return s == null ? esc(key) : fill(s, params, true); }   // for innerHTML only
  function each(sel, fn) { Array.prototype.forEach.call(document.querySelectorAll(sel), fn); }
  function loadJSON(url) { return fetch(url).then(function (r) { if (!r.ok) { throw new Error(url + " (" + r.status + ")"); } return r.json(); }); }

  function applyTexts() {
    document.documentElement.lang = state.lang;
    var root = document.documentElement;
    document.title = t(root.getAttribute("data-title") || "meta.title");
    var meta = document.querySelector('meta[name="description"]'); if (meta) { meta.setAttribute("content", t(root.getAttribute("data-description") || "meta.description")); }
    var langs = document.getElementById("langs"); if (langs) { langs.setAttribute("aria-label", t("ui.language")); }
    each("#langs button", function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-lang") === state.lang)); });
    each("[data-i18n]", function (n) {
      var soon = n.getAttribute("data-i18n-soon"), rel = state.data.release;   // release not published yet: "coming soon" instead of a dead link
      n.innerHTML = th(soon && !(rel && rel.published) ? soon : n.getAttribute("data-i18n"));
    });
    var showPublic = state.config.noindex === false;   // the author line appears only when the site is meant to be found
    each("[data-public-only]", function (n) { n.hidden = !showPublic; if (!showPublic) { n.textContent = ""; } });
    var showPatterns = state.config.patterns_public === true;   // the patterns page is built but not linked until site/config.json says so
    each("[data-if-patterns]", function (n) { n.hidden = !showPatterns; n.innerHTML = showPatterns ? th(n.getAttribute("data-if-patterns")) : ""; });
    each("[data-i18n-aria]", function (n) { n.setAttribute("aria-label", t(n.getAttribute("data-i18n-aria"))); });
    each("[data-i18n-placeholder]", function (n) { n.setAttribute("placeholder", t(n.getAttribute("data-i18n-placeholder"))); });
    each("[data-t]", function (n) { n.textContent = fill(n.getAttribute("data-t")); });
    each("a[data-keeplang]", function (a) {   // links between our own pages carry the chosen language
      if (!a.getAttribute("data-base")) { a.setAttribute("data-base", a.getAttribute("href")); }
      a.setAttribute("href", a.getAttribute("data-base") + "?lang=" + state.lang);
    });
  }
  function loadStrings(lang) {
    if (state.cache[lang]) { return Promise.resolve(state.cache[lang]); }
    var early = window.TL_EARLY;   // lang-early.js may have asked for these strings already
    if (early && early.lang === lang && early.strings) {
      window.TL_EARLY = null;
      return early.strings.then(function (s) { if (s) { state.cache[lang] = s; return s; } return loadStrings(lang); });
    }
    return loadJSON("i18n/" + lang + ".json").then(function (s) { state.cache[lang] = s; return s; });
  }
  function initialLang() {
    var q = null;
    try { q = new URLSearchParams(window.location.search).get("lang"); } catch (e) { q = null; }
    if (LANGS.indexOf(q) >= 0) { return q; }
    var saved = store("get", "tl_lang");
    if (LANGS.indexOf(saved) >= 0) { return saved; }
    var nav = ((navigator.language || "en") + "").slice(0, 2).toLowerCase();
    return LANGS.indexOf(nav) >= 0 ? nav : (LANGS.indexOf(state.config.default_language) >= 0 ? state.config.default_language : "en");
  }

  function start(opts) {
    var render = opts.render || function () {}, ready = false;
    function setLang(lang, remember) {
      if (LANGS.indexOf(lang) < 0) { lang = "en"; }
      return loadStrings(lang).then(function (s) {
        state.lang = lang; state.strings = s;
        if (remember) {
          store("set", "tl_lang", lang);
          try { var u = new URL(window.location.href); u.searchParams.set("lang", lang); window.history.replaceState(null, "", u.toString()); } catch (e) { /* ignore */ }
        }
        if (ready) { applyTexts(); render(); }
      });
    }
    each("#langs button", function (b) { b.addEventListener("click", function () { setLang(b.getAttribute("data-lang"), true); }); });
    var files = opts.data || [];
    loadStrings(initialLang()).catch(function () { return null; });   // the strings, the configuration and the data are fetched side by side
    var cfg = loadJSON("config.json").catch(function () { return state.config; });
    return Promise.all([cfg].concat(files.map(function (f) { return loadJSON("data/" + f + ".json"); })))
      .then(function (all) { state.config = all.shift(); return all; })
      .then(function (all) { files.forEach(function (f, i) { state.data[f] = all[i]; }); return setLang(initialLang(), false); })
      .then(function () { ready = true; applyTexts(); document.documentElement.classList.remove("lang-wait"); render(); })
      .catch(function (e) {
        document.documentElement.classList.remove("lang-wait");
        var p = document.createElement("p"); p.className = "warn";
        p.textContent = (state.strings["ui.load_error"] || "Could not load the data files ({error}). Open the page through a web server, not as a local file.").replace("{error}", e.message);
        var host = document.querySelector("main"); host.insertBefore(p, host.firstChild);
      });
  }
  window.TL = { state: state, nf: nf, t: t, th: th, esc: esc, fill: fill, loadJSON: loadJSON, start: start, each: each, LOCALE: LOCALE };
})();
