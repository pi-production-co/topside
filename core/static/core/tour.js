/* The welcome tour: a few skippable steps shown once to a new login (core/onboarding.py). It stores nothing in the browser; the server remembers that it was seen.
   Text is always put in with textContent, never as HTML. "?tour=1" on the Getting started page plays it again. */
(function () {
  "use strict";
  if (window.__tsTour || !window.fetch || window.top !== window) { return; }
  if (/[?&]_popup=1/.test(location.search)) { return; }
  window.__tsTour = true;
  var BASE = "/app/getting-started/tour/";
  var replay = /[?&]tour=1(&|$)/.test(location.search);

  fetch(BASE + (replay ? "?replay=1" : ""), { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (d) { if (d && d.show && d.steps && d.steps.length) { run(d.steps, d.csrf); } })
    .catch(function () { /* not signed in: no tour */ });

  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text) { e.textContent = text; }
    return e;
  }

  function run(steps, csrf) {
    var css = el("style");
    css.textContent =
      "#ts-tour-back{position:fixed;inset:0;z-index:2147483100;background:rgba(17,24,39,.55);display:flex;align-items:center;justify-content:center;padding:16px}" +
      "#ts-tour{background:#fff;color:#111827;border-radius:16px;max-width:520px;width:100%;max-height:calc(100vh - 32px);overflow:auto;box-shadow:0 20px 60px rgba(0,0,0,.4);font:15px/1.5 system-ui,sans-serif;padding:22px 24px}" +
      "html.dark #ts-tour{background:#111827;color:#f3f4f6;border:1px solid #2a2f3a}" +
      "#ts-tour h2{margin:0 0 8px;font-size:1.3rem;font-weight:750}" +
      "#ts-tour p{margin:0 0 10px;white-space:pre-line}" +
      "#ts-tour ul{list-style:none;margin:8px 0 0;padding:0}" +
      "#ts-tour li{padding:8px 0;border-top:1px solid #e5e7eb}" +
      "html.dark #ts-tour li{border-color:#2a2f3a}" +
      "#ts-tour li b{display:block} #ts-tour li span{display:block;font-size:.88rem;opacity:.75}" +
      "#ts-tour li a{color:#6d28d9;font-weight:700;text-decoration:underline} html.dark #ts-tour li a{color:#c4b5fd}" +
      "#ts-tour .nav{display:flex;align-items:center;gap:8px;margin-top:16px}" +
      "#ts-tour .dots{flex:1;display:flex;gap:6px;justify-content:center}" +
      "#ts-tour .dot{width:8px;height:8px;border-radius:50%;background:#d1d5db} #ts-tour .dot.on{background:#7c3aed}" +
      "#ts-tour button{font:inherit;font-weight:700;padding:8px 14px;border-radius:8px;border:1px solid #7c3aed;cursor:pointer}" +
      "#ts-tour .primary{background:#7c3aed;color:#fff} #ts-tour .quiet{background:transparent;color:#6d28d9} html.dark #ts-tour .quiet{color:#c4b5fd}" +
      "@media print{#ts-tour-back{display:none!important}}";
    document.head.appendChild(css);

    var back = el("div", { id: "ts-tour-back" });
    var box = el("div", { id: "ts-tour", role: "dialog", "aria-modal": "true", "aria-labelledby": "ts-tour-title" });
    back.appendChild(box);
    document.body.appendChild(back);
    var i = 0;

    function finish(skipped) {
      document.removeEventListener("keydown", onkey);
      back.parentNode && back.parentNode.removeChild(back);
      fetch(BASE + "done/", { method: "POST", keepalive: true, credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, Accept: "application/json" }, body: JSON.stringify({ skipped: !!skipped }) }).catch(function () {});
    }
    function onkey(e) { if (e.key === "Escape") { finish(true); } }
    document.addEventListener("keydown", onkey);

    function draw() {
      var s = steps[i];
      box.textContent = "";
      box.appendChild(el("h2", { id: "ts-tour-title" }, s.title));
      box.appendChild(el("p", {}, s.text));
      if (s.items && s.items.length) {
        var ul = el("ul");
        s.items.forEach(function (it) {
          var li = el("li");
          if (it.url && it.url.charAt(0) === "/" && it.url.charAt(1) !== "/") {                   // only pages of this site
            var a = el("a", { href: it.url }, it.label);
            a.addEventListener("click", function () { finish(false); });
            var b = el("b"); b.appendChild(a); li.appendChild(b);
          } else { li.appendChild(el("b", {}, it.label)); }
          if (it.text) { li.appendChild(el("span", {}, it.text)); }
          ul.appendChild(li);
        });
        box.appendChild(ul);
      }
      var nav = el("div", { class: "nav" });
      var skip = el("button", { type: "button", class: "quiet" }, i === steps.length - 1 ? "Close" : "Skip tour");
      skip.addEventListener("click", function () { finish(i !== steps.length - 1); });
      var dots = el("div", { class: "dots", "aria-hidden": "true" });
      steps.forEach(function (_, n) { dots.appendChild(el("span", { class: "dot" + (n === i ? " on" : "") })); });
      nav.appendChild(skip); nav.appendChild(dots);
      if (i > 0) { var prev = el("button", { type: "button", class: "quiet" }, "Back"); prev.addEventListener("click", function () { i -= 1; draw(); }); nav.appendChild(prev); }
      var next = el("button", { type: "button", class: "primary" }, i === steps.length - 1 ? "Done" : "Next");
      next.addEventListener("click", function () { if (i === steps.length - 1) { finish(false); } else { i += 1; draw(); } });
      nav.appendChild(next);
      box.appendChild(nav);
      next.focus();
    }
    draw();
  }
})();
