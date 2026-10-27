/* Roof pins: tap a picture of the roof to drop numbered pins. Rules and permissions live on the server (core/roof_pins.py). */
(function () {
  "use strict";
  var el = document.getElementById("roof-config");
  if (!el) return;
  var cfg = JSON.parse(el.textContent);
  var csrf = (document.querySelector("[name=csrfmiddlewaretoken]") || {}).value || "";
  var $ = function (id) { return document.getElementById(id); };
  var plan = cfg.plans.filter(function (p) { return p.id === cfg.current; })[0] || null;
  if (!plan) return;
  var ZOOMS = [1, 1.5, 2, 3, 4], zi = 0;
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
  function redraw() { drawMarkers(); drawList(); drawPanel(); $("rp-add").hidden = !cfg.canAdd || mode !== "view"; }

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
