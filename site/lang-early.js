// Runs in <head> before the first paint. The pages are pre-rendered in English; when another language will be applied, the text stays hidden
// until common.js has put it in (or 3 seconds have passed), so the page does not jump from English to the chosen language.
(function () {
  "use strict";
  var q = null, saved = null;
  try { q = new URLSearchParams(window.location.search).get("lang"); } catch (e) { q = null; }
  try { saved = window.localStorage.getItem("tl_lang"); } catch (e) { saved = null; }
  var nav = ((navigator.language || "en") + "").slice(0, 2).toLowerCase();
  var lang = q === "en" || q === "ru" ? q : (saved === "en" || saved === "ru" ? saved : (nav === "ru" ? "ru" : "en"));
  if (lang === "en") { return; }
  // start fetching the strings now; common.js picks the request up instead of waiting until the page scripts have run
  window.TL_EARLY = { lang: lang, strings: window.fetch ? window.fetch("i18n/" + lang + ".json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }) : null };
  var root = document.documentElement;
  root.lang = lang;
  root.classList.add("lang-wait");
  window.setTimeout(function () { root.classList.remove("lang-wait"); }, 3000);
})();
