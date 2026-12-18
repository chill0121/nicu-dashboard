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

// Section strip: mark the section in view (aria-current="location") and keep its chip scrolled clear.
(function () {
  var strip = document.querySelector(".jump");
  if (!strip) return;
  var links = Array.prototype.slice.call(strip.querySelectorAll("a[href^='#']"));
  var pairs = links.map(function (a) { return [a, document.getElementById(a.getAttribute("href").slice(1))]; })
    .filter(function (p) { return p[1]; });
  var ticking = false;
  var pinned = null;
  function clear(a) {
    var pad = 16;
    if (a.offsetLeft < strip.scrollLeft + pad) strip.scrollLeft = a.offsetLeft - pad;
    else if (a.offsetLeft + a.offsetWidth > strip.scrollLeft + strip.clientWidth - pad)
      strip.scrollLeft = a.offsetLeft + a.offsetWidth - strip.clientWidth + pad;
  }
  function update() {
    ticking = false;
    // A section counts once its top is within 24 px of the strip's bottom edge; anchors land 12 to 16 px below it.
    var line = strip.closest(".sections").getBoundingClientRect().bottom + 24;
    var cur = null;
    pairs.forEach(function (p) { if (p[1].getBoundingClientRect().top <= line) cur = p[0]; });
    // A short last section cannot reach the top of the page: keep the chip that was tapped until the reader scrolls.
    if (pinned) {
      var r = document.getElementById(pinned.getAttribute("href").slice(1)).getBoundingClientRect();
      if (r.top > window.innerHeight || r.bottom < line - 24) pinned = null; else cur = pinned;
    }
    pairs.forEach(function (p) {
      if (p[0] === cur) { if (p[0].getAttribute("aria-current") !== "location") { p[0].setAttribute("aria-current", "location"); clear(p[0]); } }
      else p[0].removeAttribute("aria-current");
    });
  }
  function queue() { if (!ticking) { ticking = true; window.requestAnimationFrame(update); } }
  window.addEventListener("scroll", queue, { passive: true });
  window.addEventListener("resize", queue);
  strip.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[href^='#']");
    if (a && links.indexOf(a) >= 0) { pinned = a; queue(); }
  });
  ["wheel", "touchmove", "keydown"].forEach(function (t) {
    window.addEventListener(t, function () { pinned = null; }, { passive: true });
  });
  strip.addEventListener("focusin", function (e) { if (e.target.tagName === "A") clear(e.target); });
  update();
})();
