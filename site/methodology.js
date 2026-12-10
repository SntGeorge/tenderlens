// tenderlens demo, methodology page: static text from i18n/<lang>.json (the common script fills every data-i18n element); nothing to draw.
(function () {
  "use strict";
  window.TL.start({ data: ["summary", "release"], render: function () { /* the texts are the page */ } });
})();
