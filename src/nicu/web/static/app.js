// Open the "older notes" fold when the page is opened at, or moved to, a note inside it.
// Without JavaScript the fold still opens by hand and every note stays in the page.
(function () {
  function openFor(hash) {
    if (!hash || hash.length < 2) return;
    var el = document.getElementById(decodeURIComponent(hash.slice(1)));
    var d = el && el.closest("details");
    if (d && !d.open) {
      d.open = true;
      el.scrollIntoView();
    }
  }
  window.addEventListener("hashchange", function () { openFor(location.hash); });
  openFor(location.hash);
})();

// Goals and questions start closed on phones and open from 720 px.
(function () {
  if (!window.matchMedia || !window.matchMedia("(min-width: 720px)").matches) return;
  document.querySelectorAll("details.summary-fold").forEach(function (d) { d.open = true; });
})();
