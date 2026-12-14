// Runs before first paint so the saved theme does not flash.
(function () {
  var saved = null;
  try { saved = localStorage.getItem("vea-theme"); } catch { /* storage blocked */ }
  var dark = saved ? saved === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
