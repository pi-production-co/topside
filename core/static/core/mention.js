/* @mention box for note fields (r178). Type @ and a few letters of a name; pick with the mouse, Up/Down + Enter, or Tab.
   It fills in @FirstLast (no space), which the server turns back into the person. Works on any textarea inside a [data-lg] form. */
(function () {
  var people = null, loading = false, box = null, active = -1, current = [], target = null, anchor = -1;
  function url() { try { return JSON.parse(document.getElementById('bk-log').textContent).mentions || ''; } catch (e) { return ''; } }
  function load(cb) {
    if (people) return cb();
    if (loading) return;
    var u = url(); if (!u) return;
    loading = true;
    fetch(u, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) { people = d.people || []; loading = false; cb(); }).catch(function () { loading = false; });
  }
  function close() { if (box) { box.remove(); box = null; } active = -1; current = []; }
  function norm(s) { return s.toLowerCase().replace(/[^a-z]/g, ''); }
  function open(ta, q, at) {
    var n = norm(q);
    current = people.filter(function (p) { return !n || norm(p.n).indexOf(n) === 0 || p.n.toLowerCase().split(' ').some(function (w) { return norm(w).indexOf(n) === 0; }); }).slice(0, 6);
    if (!current.length) return close();
    target = ta; anchor = at;
    if (!box) {
      box = document.createElement('div'); box.setAttribute('role', 'listbox'); box.className = 'mn-box';
      box.style.cssText = 'position:absolute;z-index:9999;background:#fff;color:#111827;border:1px solid #d1d5db;border-radius:8px;box-shadow:0 4px 14px rgba(0,0,0,.18);min-width:180px;max-width:90vw;font-size:.92rem;overflow:hidden';
      document.body.appendChild(box);
    }
    var r = ta.getBoundingClientRect();
    box.style.left = (r.left + window.scrollX + 8) + 'px'; box.style.top = (r.bottom + window.scrollY + 2) + 'px';
    active = 0; paint();
  }
  function paint() {
    box.innerHTML = '';
    current.forEach(function (p, i) {
      var d = document.createElement('div'); d.setAttribute('role', 'option'); d.textContent = p.n;
      d.style.cssText = 'padding:8px 12px;cursor:pointer;min-height:36px;' + (i === active ? 'background:#ede9fe' : '');
      d.addEventListener('mousedown', function (e) { e.preventDefault(); pick(i); });
      box.appendChild(d);
    });
  }
  function pick(i) {
    var p = current[i]; if (!p || !target) return close();
    var ta = target, v = ta.value, end = ta.selectionStart;
    ta.value = v.slice(0, anchor) + '@' + p.t + ' ' + v.slice(end);
    var pos = anchor + p.t.length + 2; ta.setSelectionRange(pos, pos); ta.focus(); close();
  }
  document.addEventListener('input', function (e) {
    var ta = e.target; if (!ta || ta.tagName !== 'TEXTAREA' || !ta.closest || !ta.closest('[data-lg]')) return;
    var before = ta.value.slice(0, ta.selectionStart), m = /(^|[\s(])@([A-Za-z][A-Za-z.'_-]{0,40})?$/.exec(before);
    if (!m) return close();
    var q = m[2] || '', at = before.length - q.length - 1;
    load(function () { open(ta, q, at); });
  });
  document.addEventListener('keydown', function (e) {
    if (!box) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); active = (active + 1) % current.length; paint(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active = (active - 1 + current.length) % current.length; paint(); }
    else if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); e.stopPropagation(); pick(active); }
    else if (e.key === 'Escape') { close(); }
  }, true);
  document.addEventListener('click', function (e) { if (box && !box.contains(e.target)) close(); });
})();
