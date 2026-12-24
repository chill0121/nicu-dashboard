// Photos page: the slider moves by day; arrows and swipes move by photo, on into the next day.
// Without JavaScript the arrows are plain links.
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var list = $("photo-list");
  if (!list) return;
  var items = Array.prototype.map.call(list.children, function (li) { return li.dataset; });
  var img = $("photo-img"), slider = $("photo-slider"), frame = $("photo");
  var at = Number(list.dataset.at), timer = null, ahead = [];

  function src(i) { return "/photos/file/" + items[i].id; }
  function load() {
    if (img.getAttribute("src") !== src(at)) img.src = src(at);
    ahead = [at - 1, at + 1].filter(function (i) { return items[i]; }).map(function (i) {
      var next = new Image();
      next.src = src(i);
      return next;
    });
  }
  function show(i, wait) {
    at = Math.max(0, Math.min(i, items.length - 1));
    var p = items[at];
    var same = items.filter(function (x) { return x.day === p.day; });
    $("photo-when").textContent = p.when;
    if ($("photo-age")) { $("photo-age").textContent = p.age; $("photo-corrected").textContent = p.corrected; }
    img.alt = "Photo from " + p.when + (p.age ? ", " + p.age : "");
    $("photo-count").textContent = same.length > 1 ? (same.indexOf(p) + 1) + " of " + same.length + " that day" : "";
    $("photo-prev").setAttribute("aria-disabled", String(at === 0));
    $("photo-next").setAttribute("aria-disabled", String(at === items.length - 1));
    if (slider) {
      slider.value = p.day;
      slider.setAttribute("aria-valuetext", p.when + (p.age ? ", " + p.age : ""));
    }
    clearTimeout(timer);
    timer = setTimeout(load, wait ? 80 : 0); // while dragging, load only where the finger rests
  }
  function step(n) { return function (e) { e.preventDefault(); show(at + n); }; }

  $("photo-prev").addEventListener("click", step(-1));
  $("photo-next").addEventListener("click", step(1));
  if (slider) slider.addEventListener("input", function () {
    show(items.findIndex(function (x) { return x.day === slider.value; }), true);
  });
  var x0 = null, y0 = null;
  frame.addEventListener("touchstart", function (e) {
    x0 = e.touches.length === 1 ? e.touches[0].clientX : null;
    y0 = e.touches[0].clientY;
  }, { passive: true });
  frame.addEventListener("touchend", function (e) {
    if (x0 === null) return;
    var dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0;
    x0 = null;
    if (Math.abs(dx) > 40 && Math.abs(dx) > 2 * Math.abs(dy)) show(at + (dx < 0 ? 1 : -1));
  }, { passive: true });
  document.addEventListener("keydown", function (e) {
    if (e.target === slider) return;
    if (e.key === "ArrowLeft") show(at - 1);
    if (e.key === "ArrowRight") show(at + 1);
  });
  show(at);
})();
