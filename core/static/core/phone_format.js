// r396: phone numbers format themselves as you type: 5015550123 -> 501-555-0123. Loaded on every page (UNFOLD "SCRIPTS").
//  - Works on any box whose name or id says "phone", and on type="tel" boxes.
//  - A leading 1 is dropped (15015550123 -> 501-555-0123).
//  - Left alone: numbers starting with + (international), and anything with more than 10 digits or letters (an extension, "ext 12").
//  - Numbers already saved are not changed until someone edits the box.
(function () {
  if (window.__phoneFormat) return;
  window.__phoneFormat = true;

  function isPhone(el) {
    if (!el || el.tagName !== "INPUT") return false;
    if (el.type === "tel") return true;
    if (el.type !== "text" && el.type !== "search" && el.type !== "") return false;
    return /phone/i.test(el.name || "") || /phone/i.test(el.id || "");
  }

  // "" when the text should be left as typed
  function format(text, finished) {
    var t = (text || "").trim();
    if (!t || t[0] === "+" || /[a-z]/i.test(t)) return "";
    var d = t.replace(/\D/g, "");
    if (d.length === 11 && d[0] === "1") d = d.slice(1);
    if (d.length > 10) return "";
    if (finished && d.length !== 10) return "";
    if (d.length <= 3) return d;
    if (d.length <= 6) return d.slice(0, 3) + "-" + d.slice(3);
    return d.slice(0, 3) + "-" + d.slice(3, 6) + "-" + d.slice(6);
  }

  document.addEventListener("input", function (e) {
    var el = e.target;
    if (!isPhone(el) || (e.inputType || "").indexOf("delete") === 0) return;   // let backspace work naturally
    if (el.selectionStart !== el.value.length) return;                         // editing in the middle: tidy up when they leave the box
    var out = format(el.value, false);
    if (out && out !== el.value) el.value = out;
  });

  document.addEventListener("focusout", function (e) {
    var el = e.target;
    if (!isPhone(el)) return;
    var out = format(el.value, true);
    if (out && out !== el.value) el.value = out;
  });

  window.__phoneFormatFn = format;      // for tests in the browser
})();
