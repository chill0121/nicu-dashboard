// Runs in the head, before the first paint. When the page was reloaded (the Refresh finished and
// the page reloads itself) or a Refresh was just pressed, mark <html> so the one-time line draw
// is skipped: the picture is already known to the reader and replaying it is noise.
(function () {
  var KEY = "nicu-refreshed";
  var flagged = false;
  try {
    flagged = window.sessionStorage.getItem(KEY) === "1";
    window.sessionStorage.removeItem(KEY);
  } catch (e) { /* storage blocked: fall back to the navigation type alone */ }
  try {
    var nav = window.performance && performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
    if (nav && nav.type === "reload") flagged = true;
  } catch (e) { /* ignore */ }
  if (flagged) document.documentElement.classList.add("no-draw");
  document.addEventListener("htmx:beforeRequest", function (ev) {
    var path = ev && ev.detail && ev.detail.pathInfo && ev.detail.pathInfo.requestPath;
    if (path && path.indexOf("/refresh") === 0) {
      try { window.sessionStorage.setItem(KEY, "1"); } catch (e) { /* ignore */ }
    }
  });
})();
