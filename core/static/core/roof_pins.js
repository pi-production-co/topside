/* Roof pins: tap a picture of the roof to drop numbered pins. Rules and permissions live on the server (core/roof_pins.py). */
(function () {
  "use strict";
  var el = document.getElementById("roof-config");
  if (!el) return;
  var cfg = JSON.parse(el.textContent);
  var csrf = (document.querySelector("[name=csrfmiddlewaretoken]") || {}).value || "";
  var $ = function (id) { return document.getElementById(id); };
  var plan = cfg.plans.filter(function (p) { return p.id === cfg.current; })[0] || null;
  var ZOOMS = [1, 1.5, 2, 3, 4], zi = 0;
  var SIZE = cfg.size || 640;
  function world(lat, lng, z) {
    var scale = 256 * Math.pow(2, z), s = Math.sin(lat * Math.PI / 180);
    return { x: (lng + 180) / 360 * scale, y: (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * scale, scale: scale };
  }
  function shifted(lat, lng, z, dx, dy) {
    var w = world(lat, lng, z), px = w.x + dx * SIZE, py = w.y + dy * SIZE;
    return { lat: Math.atan(Math.sinh(Math.PI * (1 - 2 * py / w.scale))) * 180 / Math.PI, lng: px / w.scale * 360 - 180 };
  }
  function fractionFor(plan, lat, lng) {
    var c = world(plan.lat, plan.lng, plan.zoom), p = world(lat, lng, plan.zoom);
    return { x: 0.5 + (p.x - c.x) / SIZE, y: 0.5 + (p.y - c.y) / SIZE };
  }
  function satUrl(v) {
    return cfg.sat.url + "?center=" + v.lat.toFixed(6) + "," + v.lng.toFixed(6) + "&zoom=" + v.zoom + "&size=" + SIZE + "x" + SIZE + "&scale=2&maptype=satellite&key=" + encodeURIComponent(cfg.sat.key);
  }
  /* The "add / adjust a satellite view" card: pan and zoom a live Google picture until the roof is centred. */
  var frame = null, frameFor = null;
  function initFrame() {
    var card = $("rp-sat"), open = $("rp-sat-open");
    if (!card || !open || !cfg.sat || !cfg.sat.ready) return;
    var img = $("rp-sat-img"), msg = $("rp-sat-msg");
    function paint() {
      if (!frame) return;
      $("rp-sat-lat").value = frame.lat.toFixed(6); $("rp-sat-lng").value = frame.lng.toFixed(6); $("rp-sat-zoom").value = frame.zoom;
      img.src = satUrl(frame);
    }
    function show(v, forPlan) {
      frame = { lat: v.lat, lng: v.lng, zoom: v.zoom }; frameFor = forPlan || null;
      card.hidden = false; $("rp-sat-open-p").hidden = true; msg.textContent = "";
      $("rp-sat-title").textContent = forPlan ? "Adjust the satellite view" : "Add a satellite view";
      $("rp-sat-create").hidden = !!forPlan; $("rp-sat-save").hidden = !forPlan; $("rp-sat-cancel").hidden = !forPlan;
      ["rp-sat-namep", "rp-sat-bldp"].forEach(function (id) { var n = $(id); if (n) n.hidden = !!forPlan; });
      paint(); card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    window.rpShowFrame = show;
    img.addEventListener("error", function () { msg.textContent = "Google did not send a picture. Check the Maps key, that billing is on, and that Maps Static API is allowed for it."; msg.className = "rp-msg bad"; });
    img.addEventListener("load", function () { msg.textContent = ""; msg.className = "rp-msg"; });
    open.addEventListener("click", function () { if (cfg.sat.center) show({ lat: cfg.sat.center[0], lng: cfg.sat.center[1], zoom: cfg.sat.zoom }, null); else { card.hidden = false; $("rp-sat-open-p").hidden = true; } });
    if (!cfg.sat.center) return;
    card.querySelectorAll("[data-pan]").forEach(function (b) {
      b.addEventListener("click", function () { var d = b.getAttribute("data-pan").split(",").map(Number), n = shifted(frame.lat, frame.lng, frame.zoom, d[0] * 0.25, d[1] * 0.25); frame.lat = n.lat; frame.lng = n.lng; paint(); });
    });
    $("rp-sat-in").addEventListener("click", function () { frame.zoom = Math.min(cfg.sat.max, frame.zoom + 1); paint(); });
    $("rp-sat-out").addEventListener("click", function () { frame.zoom = Math.max(cfg.sat.min, frame.zoom - 1); paint(); });
    $("rp-sat-cancel").addEventListener("click", function () { card.hidden = true; $("rp-sat-open-p").hidden = false; frameFor = null; });
    $("rp-sat-save").addEventListener("click", function () {
      if (!frameFor) return;
      post(cfg.urls.reframe.replace("/0/", "/" + frameFor + "/"), { lat: frame.lat.toFixed(6), lng: frame.lng.toFixed(6), zoom: frame.zoom }).then(function (r) {
        if (!r.ok) { msg.textContent = r.error; msg.className = "rp-msg bad"; return; }
        window.location.reload();
      });
    });
  }
  initFrame();
  if (!plan) return;
  var mode = "view", draft = null, selected = null, gps = null, showFixed = true;

  function h(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "class") n.className = attrs[k];
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), attrs[k]);
      else n.setAttribute(k, attrs[k]);
    });
    (kids || []).forEach(function (c) { if (c) n.appendChild(c); });
    return n;
  }
  function post(url, data) {
    var fd = data instanceof FormData ? data : (function () { var f = new FormData(); Object.keys(data).forEach(function (k) { f.append(k, data[k]); }); return f; })();
    return fetch(url, { method: "POST", body: fd, credentials: "same-origin", headers: { "X-CSRFToken": csrf } })
      .then(function (r) { return r.json().catch(function () { return { ok: false, error: "The server did not answer. Try again." }; }); })
      .catch(function () { return { ok: false, error: "No connection. Try again when you have signal." }; });
  }
  function say(msg, bad) { var m = $("rp-msg"); m.textContent = msg || ""; m.className = "rp-msg" + (bad ? " bad" : ""); }
  function pinById(id) { return plan.pins.filter(function (p) { return p.id === id; })[0]; }

  function drawMarkers() {
    var wrap = $("rp-markers");
    wrap.textContent = "";
    plan.pins.forEach(function (p) {
      if (p.status === "fixed" && !showFixed) return;
      var b = h("button", { type: "button", class: "rp-m k-" + p.kind + (p.status === "fixed" ? " done" : "") + (selected === p.id ? " sel" : ""), "aria-label": "Pin " + p.number + ", " + p.kind_label, text: String(p.number),
        onclick: function (e) { e.stopPropagation(); if (mode === "move") return; select(p.id); } });
      b.style.left = (p.x * 100) + "%"; b.style.top = (p.y * 100) + "%";
      wrap.appendChild(b);
    });
    if (draft) {
      var d = h("span", { class: "rp-m draft", text: "+" });
      d.style.left = (draft.x * 100) + "%"; d.style.top = (draft.y * 100) + "%";
      wrap.appendChild(d);
    }
  }

  function drawList() {
    var list = $("rp-list");
    list.textContent = "";
    var rows = plan.pins.filter(function (p) { return showFixed || p.status !== "fixed"; });
    $("rp-count").textContent = plan.pins.filter(function (p) { return p.status === "open"; }).length + " open, " + plan.pins.filter(function (p) { return p.status === "fixed"; }).length + " fixed";
    if (!rows.length) { list.appendChild(h("p", { class: "rp-empty", text: cfg.canAdd ? "No pins yet. Tap Add a pin, then tap the roof where the leak or problem is." : "No pins yet." })); return; }
    rows.forEach(function (p) {
      list.appendChild(h("button", { type: "button", class: "rp-row" + (selected === p.id ? " sel" : ""), onclick: function () { select(p.id); } }, [
        h("span", { class: "rp-m small k-" + p.kind + (p.status === "fixed" ? " done" : ""), text: String(p.number) }),
        h("span", { class: "rp-rt" }, [h("b", { text: p.kind_label + (p.status === "fixed" ? " (fixed)" : "") }), h("span", { text: p.note ? " " + p.note : "" })])
      ]));
    });
  }

  function kindSelect(value) {
    var s = h("select", { id: "rp-kind", "aria-label": "What kind of spot" });
    cfg.kinds.forEach(function (k) { var o = h("option", { value: k[0], text: k[1] }); if (k[0] === value) o.selected = true; s.appendChild(o); });
    return s;
  }

  function drawPanel() {
    var box = $("rp-panel");
    box.textContent = "";
    if (mode === "add" && !draft) { box.appendChild(h("p", { class: "rp-hint", text: "Tap the roof picture where the spot is." })); return; }
    if (draft) { drawDraft(box); return; }
    var p = selected && pinById(selected);
    if (!p) { box.hidden = true; return; }
    box.hidden = false;
    var head = h("div", { class: "rp-phead" }, [h("span", { class: "rp-m small k-" + p.kind + (p.status === "fixed" ? " done" : ""), text: String(p.number) }), h("b", { text: p.kind_label }), h("span", { class: "rp-tag " + (p.status === "fixed" ? "done" : "open"), text: p.status === "fixed" ? "Fixed" : "Open" })]);
    box.appendChild(head);
    box.appendChild(h("p", { class: "rp-by", text: "Dropped by " + (p.who || "someone") + ", " + p.when + (p.status === "fixed" ? ". Fixed by " + (p.fixed_by || "someone") + ", " + p.fixed_when + "." : "") }));
    if (p.photo) box.appendChild(h("a", { href: p.photo_full, target: "_blank", rel: "noopener" }, [h("img", { class: "rp-photo", src: p.photo, alt: "Photo of pin " + p.number })]));
    if (p.lat != null && p.lng != null) {
      box.appendChild(h("p", { class: "rp-by" }, [h("span", { text: "GPS when dropped: " + p.lat.toFixed(6) + ", " + p.lng.toFixed(6) + (p.accuracy ? " (within about " + Math.round(p.accuracy) + " m) " : " ") }),
        h("a", { href: "https://www.google.com/maps?q=" + p.lat + "," + p.lng, target: "_blank", rel: "noopener", text: "Open in Maps" })]));
    }
    if (cfg.canAdd) {
      var ta = h("textarea", { id: "rp-note", rows: "3", maxlength: "1000", "aria-label": "Note" }); ta.value = p.note;
      var ks = kindSelect(p.kind);
      box.appendChild(h("div", { class: "rp-fields" }, [ks, ta]));
      box.appendChild(h("div", { class: "rp-actions" }, [
        h("button", { type: "button", class: "rp-btn", text: "Save changes", onclick: function () { send(p, { kind: ks.value, note: ta.value }, "Saved."); } }),
        h("button", { type: "button", class: "rp-btn " + (p.status === "fixed" ? "" : "go"), text: p.status === "fixed" ? "Reopen" : "Mark fixed", onclick: function () { send(p, { fixed: p.status === "fixed" ? "0" : "1" }, p.status === "fixed" ? "Reopened." : "Marked fixed."); } }),
        h("button", { type: "button", class: "rp-btn", text: "Move it", onclick: function () { mode = "move"; say("Tap the new spot on the picture."); $("rp-stage").classList.add("adding"); } }),
        p.can_remove ? h("button", { type: "button", class: "rp-btn bad", text: "Remove", onclick: function () { remove(p); } }) : null
      ]));
    }
  }

  function drawDraft(box) {
    box.hidden = false;
    var ks = kindSelect("leak");
    var ta = h("textarea", { id: "rp-note", rows: "3", maxlength: "1000", placeholder: "What you see, how bad, what to do (optional)", "aria-label": "Note" });
    var ph = h("input", { type: "file", id: "rp-photo", accept: "image/*", capture: "environment", "aria-label": "Photo" });
    var g = h("p", { class: "rp-by", id: "rp-gps", text: gpsText() });
    box.appendChild(h("b", { text: "New pin" }));
    box.appendChild(h("div", { class: "rp-fields" }, [ks, ta, h("label", { class: "rp-by", text: "Photo (optional)" }, [ph]), g]));
    box.appendChild(h("div", { class: "rp-actions" }, [
      h("button", { type: "button", class: "rp-btn go", id: "rp-save", text: "Save pin", onclick: function () {
        var fd = new FormData();
        fd.append("plan", plan.id); fd.append("x", draft.x); fd.append("y", draft.y); fd.append("kind", ks.value); fd.append("note", ta.value);
        if (gps) { fd.append("lat", gps.lat); fd.append("lng", gps.lng); fd.append("accuracy", gps.acc); }
        if (ph.files && ph.files[0]) fd.append("photo", ph.files[0]);
        this.disabled = true; say("Saving...");
        post(cfg.urls.add, fd).then(function (r) {
          if (!r.ok) { say(r.error, true); document.getElementById("rp-save").disabled = false; return; }
          plan.pins.push(r.pin); draft = null; mode = "view"; selected = r.pin.id; $("rp-stage").classList.remove("adding"); say("Pin " + r.pin.number + " saved."); redraw();
        });
      } }),
      h("button", { type: "button", class: "rp-btn", text: "Cancel", onclick: cancelAdd })
    ]));
  }
  function gpsText() { return gps ? "Your position is saved with this pin (within about " + Math.round(gps.acc) + " m)." : (gps === false ? "No GPS position (location is blocked or unavailable). The pin still saves." : "Getting your position..."); }
  function wantGps() {
    gps = null;
    if (!navigator.geolocation) { gps = false; return; }
    navigator.geolocation.getCurrentPosition(function (pos) { gps = { lat: pos.coords.latitude, lng: pos.coords.longitude, acc: pos.coords.accuracy }; var g = $("rp-gps"); if (g) g.textContent = gpsText(); },
      function () { gps = false; var g = $("rp-gps"); if (g) g.textContent = gpsText(); }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 30000 });
  }

  function send(p, data, okMsg) {
    say("Saving...");
    post(cfg.urls.update.replace("/0/", "/" + p.id + "/"), data).then(function (r) {
      if (!r.ok) { say(r.error, true); return; }
      plan.pins[plan.pins.indexOf(p)] = r.pin; say(okMsg); redraw();
    });
  }
  function remove(p) {
    if (!window.confirm("Remove pin " + p.number + "? If the problem was repaired, use Mark fixed instead.")) return;
    post(cfg.urls.remove.replace("/0/", "/" + p.id + "/"), {}).then(function (r) {
      if (!r.ok) { say(r.error, true); return; }
      plan.pins = plan.pins.filter(function (x) { return x !== p; }); selected = null; say("Removed."); redraw();
    });
  }
  function select(id) { selected = id; draft = null; if (mode === "add") mode = "view"; redraw(); var b = $("rp-panel"); if (b && b.scrollIntoView) b.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
  function cancelAdd() { draft = null; mode = "view"; $("rp-stage").classList.remove("adding"); say(""); redraw(); }
  function redraw() {
    drawMarkers(); drawList(); drawPanel();
    $("rp-add").hidden = !cfg.canAdd || mode !== "view";
    $("rp-here").hidden = !(plan.satellite && cfg.canAdd && mode === "add" && !draft);
    $("rp-reframe").hidden = !(plan.satellite && cfg.canAdd && !plan.pins.length && mode === "view" && window.rpShowFrame);
  }
  $("rp-img").addEventListener("error", function () { if (plan.satellite) say("Google did not send the satellite picture. Check the Maps key, billing, and that Maps Static API is allowed for it.", true); });
  $("rp-here").addEventListener("click", function () {
    if (!gps) { say(gps === false ? "Your position isn't available. Tap the roof instead." : "Still getting your position. Try again in a moment.", true); return; }
    var f = fractionFor(plan, gps.lat, gps.lng);
    if (f.x < 0 || f.x > 1 || f.y < 0 || f.y > 1) { say("You are outside this picture. Tap the roof instead, or add a view that covers where you are.", true); return; }
    draft = { x: Math.round(f.x * 100000) / 100000, y: Math.round(f.y * 100000) / 100000 }; say(""); redraw();
  });
  $("rp-reframe").addEventListener("click", function () { window.rpShowFrame({ lat: plan.lat, lng: plan.lng, zoom: plan.zoom }, plan.id); });

  $("rp-img").addEventListener("click", function (e) {
    if (mode !== "add" && mode !== "move") return;
    var r = this.getBoundingClientRect();
    var x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
    if (mode === "move") {
      var p = pinById(selected); mode = "view"; $("rp-stage").classList.remove("adding"); say("");
      if (p) send(p, { x: x, y: y }, "Moved.");
      return;
    }
    draft = { x: Math.round(x * 100000) / 100000, y: Math.round(y * 100000) / 100000 };
    redraw();
  });
  $("rp-add").addEventListener("click", function () { mode = "add"; selected = null; draft = null; $("rp-stage").classList.add("adding"); say(""); wantGps(); redraw(); });
  $("rp-zoom-in").addEventListener("click", function () { zi = Math.min(ZOOMS.length - 1, zi + 1); $("rp-wrap").style.width = (ZOOMS[zi] * 100) + "%"; });
  $("rp-zoom-out").addEventListener("click", function () { zi = Math.max(0, zi - 1); $("rp-wrap").style.width = (ZOOMS[zi] * 100) + "%"; });
  $("rp-fixed").addEventListener("change", function () { showFixed = this.checked; redraw(); });
  $("rp-print").addEventListener("click", function () { window.print(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && (mode !== "view")) cancelAdd(); });
  redraw();
})();
