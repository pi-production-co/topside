/* Voice to text (r173). TopsideVoice.attach(button, textField, {url, max, key, context}) turns a button into "record, then write it into this box".
   The clip goes to the server, comes back as words, and is added to the end of the box. With no signal the recording is kept on the phone
   (IndexedDB) and written down later: on the same page when the signal returns, or the next time that page is opened. */
(function () {
  var DB = 'topside-voice-queue', ST = 'q', dbp = null, MAX_AGE = 7 * 24 * 3600 * 1000, active = null, pages = [];

  function open() {
    if (dbp) return dbp;
    dbp = new Promise(function (res, rej) {
      if (!window.indexedDB) return rej(new Error('noidb'));
      var r = indexedDB.open(DB, 1);
      r.onupgradeneeded = function () { r.result.createObjectStore(ST, { keyPath: 'id', autoIncrement: true }); };
      r.onsuccess = function () { res(r.result); };
      r.onerror = function () { rej(r.error); };
    });
    return dbp;
  }
  function tx(mode, fn) {
    return open().then(function (db) {
      return new Promise(function (res, rej) {
        var t = db.transaction(ST, mode), req = fn(t.objectStore(ST));
        t.oncomplete = function () { res(req && req.result); };
        t.onerror = t.onabort = function () { rej(t.error); };
      });
    });
  }
  var Q = {
    add: function (rec) { rec.created = Date.now(); return tx('readwrite', function (s) { return s.add(rec); }); },
    all: function () { return tx('readonly', function (s) { return s.getAll(); }).then(function (a) { return a || []; }, function () { return []; }); },
    remove: function (id) { return tx('readwrite', function (s) { return s.delete(id); }).catch(function () {}); }
  };

  function csrf() {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var i = document.querySelector('input[name=csrfmiddlewaretoken]');
    return i ? i.value : '';
  }
  function style() {
    if (document.getElementById('vc-style')) return;
    var s = document.createElement('style'); s.id = 'vc-style';
    s.textContent = '.vc-btn{display:inline-flex;align-items:center;gap:6px;min-height:34px;padding:3px 12px;border-radius:999px;border:1px solid var(--line-strong,#d1d5db);background:var(--bg,#fff);color:var(--text,#111827);font:inherit;font-size:.84rem;font-weight:650;cursor:pointer}' +
      '.vc-btn svg{width:15px;height:15px;fill:currentColor}.vc-btn.rec{background:#b91c1c;border-color:#b91c1c;color:#fff}.vc-btn.rec svg{animation:vcp 1s infinite}.vc-btn[disabled]{opacity:.6;cursor:default}' +
      '.vc-st{font-size:.8rem;color:var(--muted,#6b7280);margin-left:8px}.vc-st.err{color:#b91c1c;font-weight:650}.vc-st button{background:none;border:0;color:inherit;text-decoration:underline;cursor:pointer;font:inherit;padding:0 0 0 4px}' +
      '@keyframes vcp{50%{opacity:.35}}';
    document.head.appendChild(s);
  }
  var MIC = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2z"/></svg>';
  function supported() { return !!(window.MediaRecorder && navigator.mediaDevices && navigator.mediaDevices.getUserMedia); }
  function pickType() {
    var firefox = /firefox/i.test(navigator.userAgent);           // Firefox records Ogg natively; ask for that first there
    var c = firefox ? ['audio/ogg;codecs=opus', 'audio/ogg', 'audio/webm;codecs=opus', 'audio/webm']
                    : ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/aac', 'audio/ogg;codecs=opus'];
    for (var i = 0; i < c.length; i++) if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(c[i])) return c[i];
    return '';
  }
  function ext(type) { return /webm/.test(type) ? 'webm' : /mp4|aac|m4a/.test(type) ? 'm4a' : /ogg/.test(type) ? 'ogg' : 'webm'; }
  function fmt(sec) { return Math.floor(sec / 60) + ':' + ('0' + (sec % 60)).slice(-2); }

  function addText(field, text) {
    var v = field.value || '';
    field.value = v && !/\s$/.test(v) ? v + ' ' + text : v + text;
    field.dispatchEvent(new Event('input', { bubbles: true }));
    field.dispatchEvent(new Event('change', { bubbles: true }));
  }

  /* Send one clip. Resolves {ok, text} | {ok:false, error, retry}. */
  function send(url, blob, context) {
    var fd = new FormData();
    fd.append('audio', blob, 'clip.' + ext(blob.type)); fd.append('context', context || '');
    return fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': csrf() }, body: fd })
      .then(function (r) { return r.json().catch(function () { return { ok: false, error: 'Unexpected response from the server.', retry: true }; }); },
            function () { return { ok: false, error: 'No signal.', retry: true }; });
  }

  function attach(btn, field, o) {
    if (!btn || !field || !o || !supported()) { if (btn) btn.hidden = true; return null; }
    style();
    btn.type = 'button'; btn.classList.add('vc-btn'); btn.innerHTML = MIC + '<span>Dictate</span>'; btn.hidden = false;
    var st = document.createElement('span'); st.className = 'vc-st'; btn.insertAdjacentElement('afterend', st);
    var label = btn.querySelector('span'), rec = null, timer = null;
    var inst = { key: o.key, uid: String(o.uid || ''), field: field, st: st, url: o.url, ctx: o.context || o.key || '' };
    function say(t, err) { st.className = 'vc-st' + (err ? ' err' : ''); st.textContent = t || ''; }
    function idle() { btn.disabled = false; btn.classList.remove('rec'); label.textContent = 'Dictate'; }
    function stopTracks() { if (rec && rec.stream) rec.stream.getTracks().forEach(function (t) { t.stop(); }); }
    var SILENT = 'Your browser recorded silence. Check which microphone it is using (the microphone icon in the address bar), and that it is not muted.';
    function finish(blob, peak) {
      btn.disabled = true; label.textContent = 'Writing it down...'; say('');
      send(o.url, blob, inst.ctx).then(function (r) {
        idle();
        if (!r.ok && !r.retry && /No words/.test(r.error || '') && peak !== null && peak < 0.02) r.error = SILENT;
        if (r.ok) { addText(field, r.text); say(''); field.focus(); return; }
        if (r.retry && o.key) {
          Q.add({ key: o.key, uid: inst.uid, context: inst.ctx, blob: blob, url: o.url }).then(function () { say('Saved on this phone. It will be written down when you have signal.'); }, function () { say(r.error, true); });
        } else say(r.error || 'That did not work.', true);
      });
    }
    function start() {
      if (active) return;
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
        var type = pickType(), chunks = [], rc;
        try {
          try { rc = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream); }
          catch (e0) { rc = new MediaRecorder(stream); type = ''; }          // the browser's own format
        } catch (e) { stream.getTracks().forEach(function (t) { t.stop(); }); return say('This phone cannot record here. Use the keyboard’s microphone button.', true); }
        rec = { rc: rc, stream: stream, t0: Date.now(), peak: null }; active = inst;
        var ac = null, an = null, lv = null;                              // listens to the level so a silent microphone can be named
        try {
          var AC = window.AudioContext || window.webkitAudioContext, ua = navigator.userAgent;
          var apple = /iPad|iPhone|iPod/.test(ua) || (/safari/i.test(ua) && !/chrome|chromium|android|firefox|fxios|crios|edg/i.test(ua));
          /* never touch the audio system on Safari / iPhone: it must just record */
          if (AC && !apple) { ac = new AC(); an = ac.createAnalyser(); ac.createMediaStreamSource(stream).connect(an); lv = new Uint8Array(an.fftSize); rec.peak = 0; }
        } catch (e) { ac = an = lv = null; rec.peak = null; }
        function sample() {
          if (!an) return;
          an.getByteTimeDomainData(lv);
          for (var i = 0; i < lv.length; i++) { var d = Math.abs(lv[i] - 128) / 128; if (d > rec.peak) rec.peak = d; }
        }
        rc.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
        rc.onstop = function () {
          clearInterval(timer); sample(); stopTracks(); active = null;
          var peak = rec.peak; if (ac) { try { ac.close(); } catch (e) {} }
          var blob = new Blob(chunks, { type: (rc.mimeType || type || 'audio/webm').split(';')[0] });
          if (blob.size < 800) { idle(); if (peak !== null && peak < 0.02 && (Date.now() - rec.t0) >= 1500) return say(SILENT, true); return say('Nothing was recorded' + ((Date.now() - rec.t0) < 1500 ? ' (too short: talk for a few seconds, then tap Stop)' : '') + '. Try again, or use the keyboard’s microphone button.', true); }
          finish(blob, peak);
        };
        rc.onerror = function () { if (rc.state !== 'inactive') { try { rc.stop(); } catch (e) {} } };
        try { rc.start(1000); } catch (e) { stopTracks(); active = null; idle(); return say('This phone could not start recording. Use the keyboard’s microphone button.', true); }
        btn.classList.add('rec'); label.textContent = 'Stop 0:00'; say('');
        timer = setInterval(function () {
          sample(); var s = Math.round((Date.now() - rec.t0) / 1000); label.textContent = 'Stop ' + fmt(s);
          if (s >= (o.max || 180)) rc.stop();
        }, 250);
      }, function (err) {
        say(err && err.name === 'NotAllowedError' ? 'The microphone is blocked. Allow it for this site in your browser settings.' : 'No microphone was found.', true);
      });
    }
    btn.addEventListener('click', function () { if (rec && rec.rc.state === 'recording') rec.rc.stop(); else start(); });
    pages.push(inst); flush(); return inst;
  }

  /* Write down any clips kept from earlier, for the boxes on this page. */
  var flushing = false;
  function flush() {
    if (flushing || !pages.length) return;
    flushing = true;
    Q.all().then(function (items) {
      return items.filter(function (r) { return Date.now() - r.created < MAX_AGE; }).reduce(function (p, r) {
        return p.then(function (go) {
          var inst = pages.filter(function (i) { return i.key === r.key && i.uid === String(r.uid || ''); })[0];
          if (!go || !inst) return go;
          inst.st.className = 'vc-st'; inst.st.textContent = 'Writing down a saved recording...';
          return send(r.url, r.blob, r.context).then(function (res) {
            if (res.ok) { addText(inst.field, res.text); inst.st.textContent = ''; return Q.remove(r.id).then(function () { return true; }); }
            if (res.retry) { inst.st.textContent = 'A saved recording is waiting for signal.'; return false; }
            inst.st.className = 'vc-st err'; inst.st.textContent = res.error; return Q.remove(r.id).then(function () { return true; });
          });
        });
      }, Promise.resolve(true));
    }).catch(function () {}).then(function () { flushing = false; });
  }
  window.addEventListener('online', flush);
  window.TopsideVoice = { attach: attach, supported: supported, flush: flush };
})();
