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
  function clear(a) {
    var pad = 16;
    if (a.offsetLeft < strip.scrollLeft + pad) strip.scrollLeft = a.offsetLeft - pad;
    else if (a.offsetLeft + a.offsetWidth > strip.scrollLeft + strip.clientWidth - pad)
      strip.scrollLeft = a.offsetLeft + a.offsetWidth - strip.clientWidth + pad;
  }
  function update() {
    ticking = false;
    var line = strip.closest(".sections").getBoundingClientRect().bottom + 24;
    var cur = null;
    pairs.forEach(function (p) { if (p[1].getBoundingClientRect().top <= line) cur = p[0]; });
    pairs.forEach(function (p) {
      if (p[0] === cur) { if (p[0].getAttribute("aria-current") !== "location") { p[0].setAttribute("aria-current", "location"); clear(p[0]); } }
      else p[0].removeAttribute("aria-current");
    });
  }
  function queue() { if (!ticking) { ticking = true; window.requestAnimationFrame(update); } }
  window.addEventListener("scroll", queue, { passive: true });
  window.addEventListener("resize", queue);
  strip.addEventListener("focusin", function (e) { if (e.target.tagName === "A") clear(e.target); });
  update();
})();
