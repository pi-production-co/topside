/* Address suggestions from Google Places (API New). Works on any input carrying data-places-key,
   including rows added later to a customer's property list. If anything goes wrong the box simply
   stays an ordinary text box. */
(function () {
  if (window.__roofPlaces) return;
  window.__roofPlaces = true;
  var AUTO = 'https://places.googleapis.com/v1/places:autocomplete';
  var DETAILS = 'https://places.googleapis.com/v1/places/';
  var MIN_CHARS = 3, DELAY = 250;
  var states = new WeakMap(), box = null, owner = null, dead = false;

  function st(inp) {
    var s = states.get(inp);
    if (!s) { s = { session: '', seq: 0, timer: null, items: [], active: -1, picked: null, note: null }; states.set(inp, s); }
    return s;
  }
  function token() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) { var r = Math.random() * 16 | 0; return (c === 'x' ? r : (r & 3 | 8)).toString(16); });
  }
  function sibling(inp, name) { return document.getElementById(inp.id.replace(/address$/, name)); }
  function setVal(el, v) { if (el) { el.value = v; el.dispatchEvent(new Event('change', { bubbles: true })); } }

  function note(inp, kind, text) {
    var s = st(inp);
    if (!s.note) { s.note = document.createElement('div'); inp.insertAdjacentElement('afterend', s.note); }
    s.note.className = 'rp-note ' + kind; s.note.textContent = text;
  }
  function clearNote(inp) { var s = st(inp); if (s.note) { s.note.remove(); s.note = null; } }

  function ensureBox() {
    if (box) return box;
    box = document.createElement('div'); box.className = 'rp-box'; box.setAttribute('role', 'listbox'); box.hidden = true;
    box.addEventListener('mousedown', function (e) { e.preventDefault(); });      // keep focus in the input
    box.addEventListener('click', function (e) {
      var it = e.target.closest('.rp-item'); if (it && owner) pick(owner, +it.dataset.i);
    });
    document.body.appendChild(box); return box;
  }
  function close() { if (box) box.hidden = true; owner = null; }
  function place(inp) {
    var r = inp.getBoundingClientRect(); box.style.left = r.left + 'px'; box.style.top = (r.bottom + 2) + 'px'; box.style.width = Math.max(r.width, 280) + 'px';
  }
  function render(inp) {
    var s = st(inp); ensureBox(); owner = inp; box.textContent = '';
    s.items.forEach(function (p, i) {
      var a = document.createElement('div'); a.className = 'rp-item' + (i === s.active ? ' on' : ''); a.setAttribute('role', 'option'); a.dataset.i = i;
      var f = p.structuredFormat || {};
      a.appendChild(document.createTextNode((f.mainText && f.mainText.text) || (p.text && p.text.text) || ''));
      var sub = f.secondaryText && f.secondaryText.text;
      if (sub) { var sm = document.createElement('small'); sm.textContent = sub; a.appendChild(sm); }
      box.appendChild(a);
    });
    var foot = document.createElement('div'); foot.className = 'rp-foot'; foot.textContent = 'Powered by Google'; box.appendChild(foot);
    place(inp); box.hidden = !s.items.length;
  }

  function fail(inp, res) {
    dead = true; close();
    var why = '';
    try { why = (res && res.error && res.error.message) || ''; } catch (e) {}
    note(inp, 'warn', 'Address suggestions are unavailable' + (why ? ' (' + why + ')' : '') + '. You can still type the address yourself.');
  }

  function search(inp) {
    var s = st(inp), q = inp.value.trim(), mine = ++s.seq;
    if (dead || q.length < MIN_CHARS) { s.items = []; close(); return; }
    if (!s.session) s.session = token();
    var body = { input: q, sessionToken: s.session, includedRegionCodes: ['us'], includedPrimaryTypes: ['street_address', 'premise', 'subpremise'] };
    if (inp.dataset.placesBias) {
      var b = inp.dataset.placesBias.split(',');
      body.locationBias = { circle: { center: { latitude: +b[0], longitude: +b[1] }, radius: 50000 } };
    }
    fetch(AUTO, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Goog-Api-Key': inp.dataset.placesKey }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (r) {
        if (mine !== s.seq) return;
        if (!r.ok) return fail(inp, r.j);
        s.items = (r.j.suggestions || []).map(function (x) { return x.placePrediction; }).filter(Boolean).slice(0, 6);
        s.active = -1; render(inp);
      })
      .catch(function () { if (mine === s.seq) { dead = true; close(); note(inp, 'warn', 'Address suggestions are unavailable right now. You can still type the address yourself.'); } });
  }

  function comp(list, type, short) {
    for (var i = 0; i < list.length; i++) if (list[i].types && list[i].types.indexOf(type) >= 0) return (short ? list[i].shortText : list[i].longText) || '';
    return '';
  }

  function pick(inp, i) {
    var s = st(inp), p = s.items[i]; if (!p) return;
    close();
    fetch(DETAILS + encodeURIComponent(p.placeId) + '?sessionToken=' + encodeURIComponent(s.session), {
      headers: { 'X-Goog-Api-Key': inp.dataset.placesKey, 'X-Goog-FieldMask': 'addressComponents,location' }
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); }).then(function (r) {
      if (!r.ok) return fail(inp, r.j);
      var c = r.j.addressComponents || [], loc = r.j.location;
      var street = [comp(c, 'street_number'), comp(c, 'route')].join(' ').trim();
      var unit = comp(c, 'subpremise'); if (street && unit) street += ' #' + unit;
      if (!street) street = (p.structuredFormat && p.structuredFormat.mainText && p.structuredFormat.mainText.text) || '';
      var city = comp(c, 'locality') || comp(c, 'postal_town') || comp(c, 'sublocality_level_1') || comp(c, 'administrative_area_level_3');
      var state = comp(c, 'administrative_area_level_1', true), zip = comp(c, 'postal_code');
      var lat = sibling(inp, 'latitude'), lng = sibling(inp, 'longitude');
      s.picked = { lat: lat ? lat.value : '', lng: lng ? lng.value : '' };    // remembered so hand-editing the address afterwards can undo the map position
      inp.value = street; inp.dispatchEvent(new Event('change', { bubbles: true }));
      setVal(sibling(inp, 'city'), city);
      if (state.length === 2) setVal(sibling(inp, 'state'), state.toUpperCase());
      setVal(sibling(inp, 'zip_code'), zip);
      if (loc && lat && lng) { setVal(lat, (+loc.latitude).toFixed(6)); setVal(lng, (+loc.longitude).toFixed(6)); }
      s.session = ''; s.items = [];                                           // the session ends with the pick (one billed unit)
      note(inp, 'ok', 'Matched to a real address' + (loc ? '; map position saved.' : '.'));
    }).catch(function () { note(inp, 'warn', 'Could not load that address. Type it by hand instead.'); });
  }

  function isPlaces(t) { return t && t.matches && t.matches('input[data-places-key]'); }

  document.addEventListener('input', function (e) {
    var inp = e.target; if (!isPlaces(inp)) return;
    var s = st(inp);
    if (s.picked) {                                   // typing over a picked address: the saved map position no longer applies
      var lat = sibling(inp, 'latitude'), lng = sibling(inp, 'longitude');
      if (lat) setVal(lat, s.picked.lat); if (lng) setVal(lng, s.picked.lng);
      s.picked = null; clearNote(inp);
    }
    clearTimeout(s.timer); s.timer = setTimeout(function () { search(inp); }, DELAY);
  });
  document.addEventListener('keydown', function (e) {
    var inp = e.target; if (!isPlaces(inp) || !box || box.hidden || owner !== inp) return;
    var s = st(inp), n = s.items.length;
    if (e.key === 'ArrowDown') { s.active = (s.active + 1) % n; e.preventDefault(); render(inp); }
    else if (e.key === 'ArrowUp') { s.active = (s.active - 1 + n) % n; e.preventDefault(); render(inp); }
    else if (e.key === 'Enter' && s.active >= 0) { e.preventDefault(); pick(inp, s.active); }     // Enter without a highlight still submits the form
    else if (e.key === 'Escape') { e.preventDefault(); close(); }
  });
  document.addEventListener('focusout', function (e) { if (isPlaces(e.target)) setTimeout(close, 120); });
  window.addEventListener('scroll', function () { if (owner && box && !box.hidden) place(owner); }, true);
  window.addEventListener('resize', close);
})();
