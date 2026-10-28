/* Paper pages (r236): add/remove lines and keep the totals current as you type. The server works out the real figures on Save. */
(function () {
  "use strict";
  var sheet = document.getElementById("pp-sheet");
  if (!sheet) return;
  var box = sheet.querySelector(".pp-lines");
  if (!box) return;
  var prefix = box.getAttribute("data-prefix");
  var rows = box.querySelector(".pp-rows");
  var tpl = box.querySelector("template.pp-template");
  var total = document.querySelector('input[name="' + prefix + '-TOTAL_FORMS"]');

  function money(c) {
    var neg = c < 0; c = Math.abs(Math.round(c));
    var s = "$" + Math.floor(c / 100).toLocaleString("en-US") + "." + ("0" + (c % 100)).slice(-2);
    return neg ? "-" + s : s;
  }
  function num(el) { var v = parseFloat(String(el && el.value || "").replace(/[$,\s]/g, "")); return isNaN(v) ? 0 : v; }
  function field(row, name) { return row.querySelector('[name$="-' + name + '"]'); }
  function removed(row) { var d = field(row, "DELETE"); return !!(d && d.checked) || row.classList.contains("is-removed"); }

  function recalc() {
    var sub = 0;
    rows.querySelectorAll(".pp-row").forEach(function (row) {
      var cents = removed(row) ? 0 : Math.round(num(field(row, "quantity")) * num(field(row, "unit_price_cents")) * 100);
      var out = row.querySelector(".pp-line-total");
      if (out) out.textContent = removed(row) ? "-" : money(cents);
      sub += cents;
    });
    var rate = num(document.querySelector('[name="' + sheet.getAttribute("data-tax-field") + '"]'));
    var tax = Math.round(sub * rate);
    document.getElementById("pp-sub").textContent = money(sub);
    document.getElementById("pp-tax").textContent = money(tax);
    document.getElementById("pp-total").textContent = money(sub + tax);
  }

  function renumber() {   // keeps the lines in the order they are on the page
    var i = 0;
    rows.querySelectorAll(".pp-row").forEach(function (row) { var s = field(row, "sort_order"); if (s) s.value = i++; });
  }

  box.addEventListener("input", recalc);
  box.addEventListener("change", recalc);
  var taxEl = document.querySelector('[name="' + sheet.getAttribute("data-tax-field") + '"]');
  if (taxEl) { taxEl.addEventListener("input", recalc); taxEl.addEventListener("change", recalc); }

  box.addEventListener("click", function (ev) {
    var x = ev.target.closest && ev.target.closest(".pp-x-btn");
    if (x) {
      ev.preventDefault();
      var row = x.closest(".pp-row"), d = field(row, "DELETE"), idEl = field(row, "id");
      if (idEl && idEl.value) {                    // a saved line: mark it for deletion (can be undone until Save)
        if (d) d.checked = !d.checked;
        row.classList.toggle("is-removed", !!(d && d.checked));
      } else {                                      // a line not saved yet: just drop it
        row.parentNode.removeChild(row);
        total.value = rows.querySelectorAll(".pp-row").length;
        reindex();
      }
      recalc(); return;
    }
    if (ev.target.closest && ev.target.closest(".pp-add")) {
      ev.preventDefault();
      var n = parseInt(total.value, 10);
      var html = tpl.innerHTML.replace(/__prefix__/g, String(n));
      var holder = document.createElement("div"); holder.innerHTML = html;
      var fresh = holder.querySelector(".pp-row");
      rows.appendChild(fresh);
      total.value = n + 1;
      var q = field(fresh, "quantity"); if (q && !q.value) q.value = 1;
      renumber(); recalc();
      var d2 = field(fresh, "description"); if (d2) d2.focus();
    }
  });

  function reindex() {   // after dropping an unsaved line, names must run 0..n-1 without gaps
    var i = 0;
    rows.querySelectorAll(".pp-row").forEach(function (row) {
      row.querySelectorAll("[name],[id]").forEach(function (el) {
        ["name", "id"].forEach(function (a) {
          var v = el.getAttribute(a);
          if (v && v.indexOf(prefix + "-") !== -1) el.setAttribute(a, v.replace(new RegExp("(^|id_)" + prefix + "-\\d+-"), "$1" + prefix + "-" + i + "-"));
        });
      });
      i++;
    });
    total.value = i;
  }

  var form = document.getElementById("estimate_form") || sheet.closest("form");
  if (form) form.addEventListener("submit", renumber);
  recalc();
})();
