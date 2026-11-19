/* The help button: a small chat in the bottom-right corner that helps people find pages (core/assistant.py).
   Nothing is stored: the conversation lives in this page only and is gone when the page is left. Text is always put in with textContent, never as HTML. */
(function () {
  "use strict";
  if (window.__tsAssist || !window.fetch) { return; }
  window.__tsAssist = true;
  var BASE = "/app/assistant/";

  fetch(BASE + "status/", { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (s) { if (s && s.on) { build(s.csrf); } })
    .catch(function () { /* not signed in, or the helper is off: no button */ });

  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text) { e.textContent = text; }
    return e;
  }

  function build(csrf) {
    var css = el("style");
    css.textContent =
      "#ts-help-btn{position:fixed;right:18px;bottom:18px;z-index:2147483000;min-width:54px;height:54px;padding:0 18px;border-radius:27px;border:0;cursor:pointer;background:#7c3aed;color:#fff;font:700 15px/1 system-ui,sans-serif;box-shadow:0 6px 18px rgba(0,0,0,.28);display:flex;align-items:center;justify-content:center;gap:8px}" +
      "#ts-help-btn .q{font-size:24px;line-height:1}" +
      "@media (max-width:640px){#ts-help-btn{width:54px;padding:0}#ts-help-btn .t{display:none}}" +
      "#ts-help-btn:focus-visible{outline:3px solid #fff;outline-offset:2px;box-shadow:0 0 0 5px #7c3aed}" +
      "#ts-help{position:fixed;right:18px;bottom:84px;z-index:2147483000;width:350px;max-width:calc(100vw - 24px);max-height:min(560px,calc(100vh - 110px));display:none;flex-direction:column;background:#fff;color:#111827;border:1px solid #e5e7eb;border-radius:14px;box-shadow:0 12px 36px rgba(0,0,0,.28);font:14px/1.45 system-ui,sans-serif}" +
      "html.dark #ts-help{background:#111827;color:#f3f4f6;border-color:#2a2f3a}" +
      "#ts-help.open{display:flex}" +
      "#ts-help header{display:flex;align-items:center;justify-content:space-between;padding:10px 14px;border-bottom:1px solid #e5e7eb;font-weight:700}" +
      "html.dark #ts-help header{border-color:#2a2f3a}" +
      "#ts-help header button{background:none;border:0;color:inherit;cursor:pointer;font-size:13px;opacity:.75}" +
      "#ts-help .msgs{overflow:auto;padding:10px 14px;flex:1;min-height:120px}" +
      "#ts-help .m{margin:0 0 10px;padding:8px 11px;border-radius:10px;max-width:92%;white-space:pre-wrap;overflow-wrap:anywhere}" +
      "#ts-help .me{background:#7c3aed;color:#fff;margin-left:auto}" +
      "#ts-help .bot{background:#f3f4f6;color:#111827}" +
      "html.dark #ts-help .bot{background:#1f2937;color:#f3f4f6}" +
      "#ts-help .links{margin:6px 0 0;padding:0;list-style:none}" +
      "#ts-help .links li{margin:5px 0}" +
      "#ts-help .links a{color:#6d28d9;font-weight:700;text-decoration:underline}" +
      "html.dark #ts-help .links a{color:#c4b5fd}" +
      "#ts-help .links small{display:block;opacity:.7}" +
      "#ts-help form{display:flex;gap:6px;padding:10px 14px 4px}" +
      "#ts-help input{flex:1;min-width:0;padding:8px 10px;border:1px solid #d1d5db;border-radius:8px;background:#fff;color:#111827;font:inherit}" +
      "html.dark #ts-help input{background:#0b1220;color:#f3f4f6;border-color:#374151}" +
      "#ts-help form button{padding:8px 12px;border:0;border-radius:8px;background:#7c3aed;color:#fff;font-weight:700;cursor:pointer}" +
      "#ts-help form button[disabled]{opacity:.5;cursor:default}" +
      "#ts-help .note{padding:0 14px 10px;font-size:11.5px;opacity:.7}" +
      "@media print{#ts-help-btn,#ts-help{display:none!important}}";
    document.head.appendChild(css);

    var btn = el("button", { id: "ts-help-btn", type: "button", "aria-label": "Ask Topside: ask where to find something", "aria-expanded": "false", "aria-controls": "ts-help", title: "Ask Topside where to find something" });
    btn.appendChild(el("span", { class: "q", "aria-hidden": "true" }, "?"));
    btn.appendChild(el("span", { class: "t" }, "Ask Topside"));
    var box = el("div", { id: "ts-help", role: "dialog", "aria-label": "Help" });
    var head = el("header");
    head.appendChild(el("span", {}, "Ask Topside"));
    var clear = el("button", { type: "button" }, "Clear");
    head.appendChild(clear);
    var msgs = el("div", { class: "msgs", "aria-live": "polite" });
    var form = el("form");
    var input = el("input", { type: "text", maxlength: "400", placeholder: "For example: send a purchase order", "aria-label": "What are you looking for?", autocomplete: "off" });
    var send = el("button", { type: "submit" }, "Ask");
    form.appendChild(input); form.appendChild(send);
    var note = el("div", { class: "note" }, "Finds pages for you; it can't see customers or change anything. Please don't type customer names or private details. Nothing you type here is saved.");
    var fb = el("div", { class: "note" });
    var fbLink = el("a", { href: "/app/feedback/" }, "Something confusing? Tell us.");
    fbLink.style.cssText = "text-decoration:underline;font-weight:700";
    fbLink.addEventListener("click", function () { fbLink.href = "/app/feedback/?from=" + encodeURIComponent(location.pathname) + "&title=" + encodeURIComponent((document.title || "").slice(0, 120)); });      // the page you were on, without its search or details
    fb.appendChild(fbLink);
    box.appendChild(head); box.appendChild(msgs); box.appendChild(form); box.appendChild(note); box.appendChild(fb);
    document.body.appendChild(box); document.body.appendChild(btn);

    var history = [];
    var busy = false;

    // Keep clear of the Save bar: on a form page it sits along the bottom edge (id "submit-row"), so lift the button above it, and drop back down when it is out of the way.
    function place() {
      var bar = document.getElementById("submit-row");
      var lift = 18;
      if (bar) {
        var r = bar.getBoundingClientRect();
        if (r.height && r.top < window.innerHeight && r.bottom > window.innerHeight - 100) { lift = Math.round(window.innerHeight - r.top) + 14; }
      }
      btn.style.bottom = lift + "px";
      box.style.bottom = (lift + 66) + "px";
      box.style.maxHeight = "min(560px," + "calc(100vh - " + (lift + 92) + "px))";
    }
    place();
    window.addEventListener("scroll", place, { passive: true });
    window.addEventListener("resize", place);
    window.addEventListener("load", place);
    if (window.ResizeObserver) { var ro = new ResizeObserver(place); ro.observe(document.body); }

    function say(who, text, links) {
      var m = el("div", { class: "m " + (who === "me" ? "me" : "bot") });
      m.appendChild(document.createTextNode(text));
      if (links && links.length) {
        var ul = el("ul", { class: "links" });
        links.forEach(function (l) {
          if (typeof l.url !== "string" || l.url.charAt(0) !== "/" || l.url.charAt(1) === "/") { return; }      // only pages of this site
          var li = el("li");
          li.appendChild(el("a", { href: l.url }, l.title));
          if (l.where) { li.appendChild(el("small", {}, l.where)); }
          ul.appendChild(li);
        });
        if (ul.children.length) { m.appendChild(ul); }
      }
      msgs.appendChild(m);
      msgs.scrollTop = msgs.scrollHeight;
    }

    function open(on) {
      box.classList.toggle("open", on);
      btn.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) {
        if (!msgs.children.length) { say("bot", "Hi! Tell me what you're trying to find or do, and I'll point you to the right page."); }
        input.focus();
      } else { btn.focus(); }
    }

    btn.addEventListener("click", function () { open(!box.classList.contains("open")); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && box.classList.contains("open")) { open(false); } });
    clear.addEventListener("click", function () { history = []; msgs.textContent = ""; say("bot", "Cleared. What are you looking for?"); input.focus(); });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var q = input.value.trim();
      if (!q || busy) { return; }
      busy = true; send.disabled = true; input.value = "";
      say("me", q);
      fetch(BASE + "ask/", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, Accept: "application/json" },
        body: JSON.stringify({ question: q, history: history.slice(-4) })
      }).then(function (r) { return r.json().catch(function () { return { error: "The help button could not answer just now." }; }); })
        .then(function (d) {
          if (d.error) { say("bot", d.error + (d.detail ? "\n\nFor the owner: " + d.detail : "")); return; }
          history.push({ role: "user", content: q }, { role: "assistant", content: d.answer });
          say("bot", d.answer, d.links);
        })
        .catch(function () { say("bot", "I could not reach the server. Please try again."); })
        .then(function () { busy = false; send.disabled = false; input.focus(); });
    });
  }
})();
