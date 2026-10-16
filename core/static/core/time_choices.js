// A better time picker for every time box (schedule visits, time entries, estimates...).
//  - The clock icon (and clicking the box) opens a list of times every 15 minutes, 12:00 AM to 11:45 PM.
//  - You can still type: "7", "7a", "7:30 pm", "1530", "noon" all work (a bare 1 to 5 means the afternoon) and are tidied up when you leave the box.
// The box keeps its usual 24-hour value (07:30:00), so saving works as before. Loaded on every page (UNFOLD "SCRIPTS").
(function () {
  if (window.__timeChoices) return;
  window.__timeChoices = true;

  var STEP = 15, list = null, owner = null;

  function two(n) { return (n < 10 ? "0" : "") + n; }
  function label(h, m) { var ap = h < 12 ? "AM" : "PM", hh = h % 12 || 12; return hh + ":" + two(m) + " " + ap; }
  function value(h, m) { return two(h) + ":" + two(m) + ":00"; }

  // "7", "7a", "7am", "7:30 pm", "730", "1530", "7.30", "noon", "midnight" -> "HH:MM:SS"; "" if not understood
  function parse(text) {
    var t = (text || "").trim().toLowerCase().replace(/\./g, ":").replace(/\s+/g, "");
    if (!t) return "";
    if (t === "noon") return "12:00:00";
    if (t === "midnight") return "00:00:00";
    var m = /^(\d{1,2}):?(\d{2})?(?::(\d{2}))?(a|am|p|pm)?$/.exec(t);
    if (!m) return "";
    var h = parseInt(m[1], 10), min = m[2] ? parseInt(m[2], 10) : 0, ap = m[4];
    if (/^\d{3,4}$/.test(t.replace(/(a|am|p|pm)$/, ""))) {            // 730 or 1530
      var digits = t.replace(/(a|am|p|pm)$/, "");
      h = parseInt(digits.slice(0, digits.length - 2), 10); min = parseInt(digits.slice(-2), 10);
    }
    if (min > 59 || h > 24) return "";
    if (ap) { if (h < 1 || h > 12) return ""; if (ap[0] === "p" && h < 12) h += 12; if (ap[0] === "a" && h === 12) h = 0; }
    else if (h >= 1 && h <= 5) h += 12;                      // no AM/PM typed: 1 to 5 means afternoon (nobody books a 4 AM visit); 6 to 11 stay morning, 12 is noon
    if (h === 24) h = 0;
    return value(h, min);
  }

  function css() {
    if (document.getElementById("tc-style")) return;
    var s = document.createElement("style"); s.id = "tc-style";
    s.textContent = ".tc-list{position:fixed;z-index:10000;background:#fff;color:#111827;border:1px solid #d1d5db;border-radius:8px;box-shadow:0 10px 25px rgba(0,0,0,.18);max-height:264px;overflow-y:auto;padding:4px;min-width:130px}" +
      ".tc-list button{display:block;width:100%;text-align:left;border:0;background:none;color:inherit;font:inherit;font-size:14px;padding:6px 12px;border-radius:6px;cursor:pointer}" +
      ".tc-list button:hover{background:#f3f4f6}.tc-list button.on{background:#7c3aed;color:#fff}" +
      ".dark .tc-list{background:#1f2937;color:#f3f4f6;border-color:#374151}.dark .tc-list button:hover{background:#374151}";
    document.head.appendChild(s);
  }

  function close() { if (list) { list.remove(); list = null; } owner = null; }

  function open(input) {
    close(); css(); owner = input;
    var current = parse(input.value) || input.value, scrollTo = null;
    list = document.createElement("div"); list.className = "tc-list"; list.setAttribute("role", "listbox");
    for (var mins = 0; mins < 24 * 60; mins += STEP) {
      var h = Math.floor(mins / 60), m = mins % 60, b = document.createElement("button");
      b.type = "button"; b.textContent = label(h, m); b.dataset.v = value(h, m);
      if (b.dataset.v === current) { b.className = "on"; scrollTo = b; }
      if (!scrollTo && b.dataset.v === "07:00:00") b.dataset.def = "1";
      list.appendChild(b);
    }
    document.body.appendChild(list);
    var r = input.getBoundingClientRect(), below = window.innerHeight - r.bottom;
    list.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 150)) + "px";
    list.style.top = (below > 280 ? r.bottom + 4 : Math.max(8, r.top - 268)) + "px";
    var target = scrollTo || list.querySelector("[data-def]");
    if (target) list.scrollTop = Math.max(0, target.offsetTop - 90);
  }

  function setValue(input, v) {
    input.value = v;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("click", function (e) {
    var pick = e.target.closest && e.target.closest(".tc-list button");
    if (pick && owner) { var inp = owner; setValue(inp, pick.dataset.v); close(); inp.focus(); return; }
    var clock = e.target.closest && e.target.closest(".datetimeshortcuts button");
    if (clock) {                                              // replace Django's five-choice clock popup
      var box = clock.closest(".datetimeshortcuts"), input = box && box.previousElementSibling;
      while (input && !(input.matches && input.matches("input.vTimeField"))) input = input.previousElementSibling;
      if (input) { e.preventDefault(); e.stopImmediatePropagation(); if (owner === input) close(); else open(input); return; }
    }
    var field = e.target.closest && e.target.closest("input.vTimeField");
    if (field) { if (owner !== field) open(field); return; }
    if (list && !e.target.closest(".tc-list")) close();
  }, true);

  document.addEventListener("keydown", function (e) { if (e.key === "Escape" || e.key === "Tab") close(); }, true);
  window.addEventListener("scroll", function (e) { if (list && !(e.target.closest && e.target.closest(".tc-list"))) close(); }, true);

  document.addEventListener("focusout", function (e) {         // tidy up what was typed
    var f = e.target;
    if (!f.matches || !f.matches("input.vTimeField")) return;
    var v = parse(f.value);
    if (v && v !== f.value) setValue(f, v);
  }, true);
})();
