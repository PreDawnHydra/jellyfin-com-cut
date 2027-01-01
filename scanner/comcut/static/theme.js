// Runs before the page is drawn, so that the chosen theme never flashes.
(function () {
  "use strict";
  let saved = null;
  try { saved = localStorage.getItem("theme"); } catch { /* storage is blocked */ }
  document.documentElement.dataset.theme = ["clear", "graphite", "silver"].includes(saved) ? saved : "clear";
})();
