// r398: the Add schedule entry form.
//  - Estimates and inspections show the Estimator checkboxes; every other visit shows Crew / Or a subcontractor / More people.
//  - "Who is free" shows the week around the chosen day for the people who can be picked (core/visit_availability.py), and warns
//    when the chosen time overlaps something they already have. Click a day to move the visit there; click a name to pick them.
(function () {
  if (window.__visitForm) return;
  window.__visitForm = true;
  var ESTIMATE_KINDS = ["estimate", "inspection"];
  var DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]; }); }
  function row(name) { var el = $(".field-" + name); return el ? (el.closest(".form-row") || el) : null; }
  function show(el, on) { if (el) el.style.display = on ? "" : "none"; }
  function parseDay(s) { var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || ""); return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null; }
  function iso(d) { var two = function (n) { return (n < 10 ? "0" : "") + n; }; return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()); }
  function addDays(s, n) { var d = parseDay(s); d.setDate(d.getDate() + n); return iso(d); }

  function setUp() {
    var box = $("#va"), kind = $('select[name="kind"]');
    if (!kind) return;
    var startDay = $('input[name="starts_at_0"]'), startTime = $('input[name="starts_at_1"]');
    var endDay = $('input[name="ends_at_0"]'), endTime = $('input[name="ends_at_1"]');
    var crew = $('select[name="assigned_crew"]'), sub = $('select[name="assigned_subcontractor"]');
    var viewDay = null, timer = null, last = null;

    function isEstimate() { return ESTIMATE_KINDS.indexOf(kind.value) >= 0; }

    function toggle() {
      var est = isEstimate();
      show(row("estimators"), est && kind.value);
      show(row("assigned_crew"), !est && kind.value);
      show(row("employees"), !est && kind.value);
    }

    function picked() {
      var keys = [];
      if (isEstimate()) {
        $all('input[name="estimators"]:checked').forEach(function (c) { keys.push("emp:" + c.value); });
      } else {
        if (crew && crew.value) keys.push("crew:" + crew.value);
        if (sub && sub.value) keys.push("sub:" + sub.value);
        $all('input[name="employees"]:checked').forEach(function (c) { keys.push("emp:" + c.value); });
      }
      return keys;
    }

    // the visit's start and end as Date objects, or null
    function chosen() {
      var d1 = parseDay(startDay && startDay.value), d2 = parseDay(endDay && endDay.value) || d1;
      var t = function (el) { var m = /^(\d{1,2}):(\d{2})/.exec(el && el.value || ""); return m ? [+m[1], +m[2]] : null; };
      var a = t(startTime), b = t(endTime);
      if (!d1 || !a || !b) return null;
      var s = new Date(d1), e = new Date(d2);
      s.setHours(a[0], a[1], 0, 0); e.setHours(b[0], b[1], 0, 0);
      return e > s ? {start: s, end: e} : null;
    }

    function load() {
      if (!box) return;
      if (!kind.value) { box.innerHTML = '<p class="va-note">Pick a visit type and a day to see who is free.</p>'; return; }
      var day = viewDay || (startDay && startDay.value) || iso(new Date());
      var url = box.dataset.url + "?day=" + encodeURIComponent(day) + "&kind=" + encodeURIComponent(kind.value) +
        "&picked=" + encodeURIComponent(picked().join(",")) + (box.dataset.exclude ? "&exclude=" + box.dataset.exclude : "");
      fetch(url, {credentials: "same-origin"}).then(function (r) { return r.json(); }).then(function (data) { last = data; render(); })
        .catch(function () { box.innerHTML = '<p class="va-note">Could not load the schedule. Check the connection and try again.</p>'; });
    }

    function render() {
      var data = last;
      if (!data || !data.lanes) return;
      var pick = picked(), when = chosen(), chosenDay = startDay && startDay.value;
      var warn = [], seen = {};
      data.lanes.forEach(function (lane) {
        if (pick.indexOf(lane.key) < 0 || !when) return;
        Object.keys(lane.days).forEach(function (d) {
          lane.days[d].forEach(function (it) {
            var k = lane.key + "/" + it.id;
            if (!seen[k] && new Date(it.start) < when.end && new Date(it.end) > when.start) {
              seen[k] = true;
              warn.push(lane.label + " already has " + it.what.toLowerCase() + " " + it.time + (it.who ? " (" + it.who + ")" : ""));
            }
          });
        });
      });
      var h = '<div class="va-bar"><button type="button" class="va-nav" data-go="-7" aria-label="Previous week">&lsaquo;</button>' +
        '<b>Week of ' + esc(new Date(parseDay(data.start)).toLocaleDateString(undefined, {month: "short", day: "numeric"})) + '</b>' +
        '<button type="button" class="va-nav" data-go="7" aria-label="Next week">&rsaquo;</button>' +
        '<span class="va-note">' + (isEstimate() ? "Estimators" : "Crews and subcontractors") + '. Click a day to book it; click a name to pick them.</span></div>';
      if (warn.length) h += '<div class="va-warn" role="alert">&#9888; ' + warn.map(esc).join("<br>&#9888; ") + '</div>';
      else if (when && pick.length) h += '<div class="va-ok">No overlaps at that time.</div>';
      if (!data.lanes.length) {
        h += '<p class="va-note">' + (isEstimate() ? "No estimators yet. Give someone the Sales role on their employee page." : "No active crews or subcontractors yet.") + '</p>';
        box.innerHTML = h; return;
      }
      h += '<div class="va-scroll"><table class="va-t"><thead><tr><th></th>';
      data.days.forEach(function (d) {
        var dt = parseDay(d), cls = (d === chosenDay ? " va-on" : "") + (d === data.today ? " va-today" : "") + (d < data.today ? " va-past" : "");
        h += '<th class="va-day' + cls + '"><button type="button" data-day="' + d + '">' + DAY_NAMES[dt.getDay()] + " " + dt.getDate() + '</button></th>';
      });
      h += '</tr></thead><tbody>';
      data.lanes.forEach(function (lane) {
        var on = pick.indexOf(lane.key) >= 0;
        h += '<tr class="' + (on ? "va-picked" : "") + '"><th><button type="button" data-lane="' + esc(lane.key) + '" title="' + (on ? "Picked" : "Pick") + '">' + (on ? "&#10003; " : "") + esc(lane.label) + '</button></th>';
        data.days.forEach(function (d) {
          var items = lane.days[d] || [];
          h += '<td class="' + (d === chosenDay ? "va-on" : "") + '">' + (items.length ? items.map(function (it) {
            return '<span class="va-busy" title="' + esc(it.what + (it.who ? " - " + it.who : "")) + '">' + esc(it.time) + '<small>' + esc(it.who || it.what) + '</small></span>';
          }).join("") : '<span class="va-free">Free</span>') + '</td>';
        });
        h += '</tr>';
      });
      box.innerHTML = h + '</tbody></table></div>';
    }

    function pickLane(key) {
      var parts = key.split(":"), id = parts[1];
      if (parts[0] === "crew" && crew) { crew.value = id; crew.dispatchEvent(new Event("change", {bubbles: true})); if (sub) sub.value = ""; }
      else if (parts[0] === "sub" && sub) { sub.value = id; sub.dispatchEvent(new Event("change", {bubbles: true})); if (crew) crew.value = ""; }
      else {
        var c = $('input[name="' + (isEstimate() ? "estimators" : "employees") + '"][value="' + id + '"]');
        if (c) { c.checked = !c.checked; }
      }
      load();
    }

    if (box) {
      var ro = box.closest(".readonly"); if (ro) ro.style.maxWidth = "none";
      box.addEventListener("click", function (e) {
        var b = e.target.closest("button"); if (!b) return;
        if (b.dataset.go) { viewDay = addDays((last && last.start) || iso(new Date()), +b.dataset.go); load(); }
        else if (b.dataset.day) {
          var moved = endDay && startDay && endDay.value === startDay.value;
          if (startDay) startDay.value = b.dataset.day;
          if (endDay && (moved || !endDay.value || endDay.value < b.dataset.day)) endDay.value = b.dataset.day;
          viewDay = null; render();
        }
        else if (b.dataset.lane) pickLane(b.dataset.lane);
      });
    }

    function later() { clearTimeout(timer); timer = setTimeout(function () { viewDay = null; load(); }, 250); }
    kind.addEventListener("change", function () { toggle(); later(); });
    document.addEventListener("change", function (e) {
      var n = e.target && e.target.name || "";
      if (/^(starts_at|ends_at)/.test(n)) { if (n === "starts_at_0" && endDay && startDay && (!endDay.value || endDay.value < startDay.value)) endDay.value = startDay.value; later(); }
      else if (/^(estimators|employees|assigned_crew|assigned_subcontractor)$/.test(n)) render();
    });
    document.addEventListener("focusout", function (e) { if (/^(starts_at|ends_at)_1$/.test(e.target && e.target.name || "")) setTimeout(render, 50); });
    toggle();
    load();
  }

  var css = document.createElement("style");
  css.textContent =
    "#va{width:100%}#va .va-note{color:var(--ds-muted,#6b7280);font-size:.85rem;margin:0}" +
    "#va .va-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}" +
    "#va .va-nav{border:1px solid var(--ds-line,#e5e7eb);border-radius:6px;padding:0 10px;line-height:28px;background:var(--ds-surface,#fff)}" +
    "#va .va-warn{background:var(--ds-warn-bg,#fef3c7);color:var(--ds-warn,#92400e);border-radius:8px;padding:8px 10px;margin-bottom:8px;font-weight:600;font-size:.9rem}" +
    "#va .va-ok{color:var(--ds-good,#15803d);font-size:.9rem;margin-bottom:8px;font-weight:600}" +
    "#va .va-scroll{overflow-x:auto;border:1px solid var(--ds-line,#e5e7eb);border-radius:10px}" +
    "#va .va-t{border-collapse:collapse;width:100%;font-size:.8rem;min-width:640px}" +
    "#va .va-t th,#va .va-t td{border-top:1px solid var(--ds-line,#e5e7eb);padding:4px 6px;vertical-align:top;text-align:left}" +
    "#va .va-t thead th{border-top:0;white-space:nowrap}#va .va-t tbody th{white-space:nowrap;font-weight:600}" +
    "#va .va-t button{background:none;border:0;padding:0;font:inherit;color:inherit;cursor:pointer;text-align:left}" +
    "#va .va-t button:hover{color:var(--ds-link,#2563eb);text-decoration:underline}" +
    "#va .va-on{background:var(--ds-tint,#eef2ff)}#va .va-today button{color:var(--ds-primary,#7c3aed);font-weight:700}#va .va-past{opacity:.55}" +
    "#va .va-picked th{color:var(--ds-primary,#7c3aed)}" +
    "#va .va-busy{display:block;background:var(--ds-surface-2,#f3f4f6);border-radius:5px;padding:2px 5px;margin:1px 0;white-space:nowrap}" +
    "#va .va-busy small{display:block;color:var(--ds-muted,#6b7280);overflow:hidden;text-overflow:ellipsis;max-width:120px}" +
    "#va .va-free{color:var(--ds-good,#15803d);opacity:.75}";
  document.head.appendChild(css);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", setUp); else setUp();
})();
