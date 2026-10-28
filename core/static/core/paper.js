/* Paper pages (r236): add/remove lines and keep the totals current as you type. The server works out the real figures on Save. */
(function () {
  "use strict";
  var sheet = document.getElementById("pp-sheet");
  if (!sheet) return;

  function money(c) {
    var neg = c < 0; c = Math.abs(Math.round(c));
    var s = "$" + Math.floor(c / 100).toLocaleString("en-US") + "." + ("0" + (c % 100)).slice(-2);
    return neg ? "-" + s : s;
  }
  function num(el) { var v = parseFloat(String(el && el.value || "").replace(/[$,\s]/g, "")); return isNaN(v) ? 0 : v; }
  function field(row, name) { return row.querySelector('[name$="-' + name + '"]'); }
  function removed(row) { var d = field(row, "DELETE"); return !!(d && d.checked) || row.classList.contains("is-removed"); }
  function setText(id, text) { var e = document.getElementById(id); if (e) e.textContent = text; }

  function calcWork() {   // the subcontractor work order: squares x rate
    var wo = document.getElementById("pp-wo"); if (!wo) return;
    function f(n) { return wo.ownerDocument.querySelector('[name="' + n + '"]'); }
    var rate = num(f("rate_per_square_cents")), agreed = num(f("agreed_squares")), fin = f("final_squares");
    var finSq = fin && String(fin.value).trim() !== "" ? num(fin) : agreed;
    setText("pp-agreed", money(Math.round(agreed * rate * 100)));
    setText("pp-final", money(Math.round(finSq * rate * 100)));
  }
  ["rate_per_square_cents", "agreed_squares", "final_squares"].forEach(function (n) {
    var el = document.querySelector('[name="' + n + '"]');
    if (el) { el.addEventListener("input", calcWork); el.addEventListener("change", calcWork); }
  });

  var taxEl = document.querySelector('[name="' + (sheet.getAttribute("data-tax-field") || "") + '"]');
  var fixedTax = sheet.getAttribute("data-tax-rate");           // a read-only rate (progress-billing application)

  function recalc() {
    var sub = 0;
    sheet.querySelectorAll('.pp-lines[data-role="lines"]').forEach(function (box) {
      var price = box.getAttribute("data-price");
      box.querySelectorAll(".pp-row").forEach(function (row) {
        var cents = removed(row) ? 0 : Math.round(num(field(row, "quantity")) * num(field(row, price)) * 100);
        var out = row.querySelector(".pp-line-total");
        if (out) out.textContent = removed(row) ? "-" : money(cents);
        sub += cents;
      });
    });
    var rate = taxEl ? num(taxEl) : (fixedTax ? parseFloat(fixedTax) || 0 : 0);
    var tax = Math.round(sub * rate), tot = sub + tax;
    setText("pp-sub", money(sub)); setText("pp-tax", money(tax)); setText("pp-total", money(tot));
    var paid = parseInt(sheet.getAttribute("data-paid-cents") || "0", 10), cred = parseInt(sheet.getAttribute("data-credit-cents") || "0", 10);
    var pays = sheet.querySelector('.pp-lines[data-role="payments"]');
    if (pays) {
      paid = 0;
      pays.querySelectorAll(".pp-row").forEach(function (row) { if (!removed(row)) paid += Math.round(num(field(row, "amount_cents")) * 100); });
    }
    setText("pp-paid", money(paid));
    if (document.getElementById("pp-balance")) setText("pp-balance", money(tot - paid - cred));
  }

  function renumber(box) {
    var i = 0;
    box.querySelectorAll(".pp-row").forEach(function (row) { var s = field(row, "sort_order"); if (s) s.value = i++; });
  }

  function reindex(box, prefix) {   // after dropping an unsaved row the names must run 0..n-1 without gaps
    var i = 0, re = new RegExp("(^|id_)" + prefix + "-\\d+-");
    box.querySelectorAll(".pp-row").forEach(function (row) {
      row.querySelectorAll("[name],[id]").forEach(function (el) {
        ["name", "id"].forEach(function (a) {
          var v = el.getAttribute(a);
          if (v && v.indexOf(prefix + "-") !== -1) el.setAttribute(a, v.replace(re, "$1" + prefix + "-" + i + "-"));
        });
      });
      i++;
    });
    document.querySelector('input[name="' + prefix + '-TOTAL_FORMS"]').value = i;
  }

  sheet.querySelectorAll(".pp-lines[data-prefix]").forEach(function (box) {
    var prefix = box.getAttribute("data-prefix"), rows = box.querySelector(".pp-rows"), tpl = box.querySelector("template.pp-template");
    var total = document.querySelector('input[name="' + prefix + '-TOTAL_FORMS"]');
    box.addEventListener("input", recalc);
    box.addEventListener("change", recalc);
    box.addEventListener("click", function (ev) {
      var x = ev.target.closest && ev.target.closest(".pp-x-btn");
      if (x) {
        ev.preventDefault();
        var row = x.closest(".pp-row"), d = field(row, "DELETE"), idEl = field(row, "id");
        if (idEl && idEl.value) {                    // a saved row: mark it for deletion (can be undone until Save)
          if (d) d.checked = !d.checked;
          row.classList.toggle("is-removed", !!(d && d.checked));
        } else {                                      // a row not saved yet: just drop it
          row.parentNode.removeChild(row);
          reindex(box, prefix);
        }
        recalc(); return;
      }
      if (ev.target.closest && ev.target.closest(".pp-add")) {
        ev.preventDefault();
        var n = parseInt(total.value, 10);
        var holder = document.createElement("div");
        holder.innerHTML = tpl.innerHTML.replace(/__prefix__/g, String(n));
        var fresh = holder.querySelector(".pp-row");
        rows.appendChild(fresh);
        total.value = n + 1;
        var q = field(fresh, "quantity"); if (q && !q.value) q.value = 1;
        renumber(box); recalc();
        var first = fresh.querySelector("input:not([type=hidden]):not([type=checkbox]), select");
        var d2 = field(fresh, "description") || first; if (d2) d2.focus();
      }
    });
  });

  if (taxEl) { taxEl.addEventListener("input", recalc); taxEl.addEventListener("change", recalc); }
  var form = sheet.closest("form");
  if (form) form.addEventListener("submit", function () { sheet.querySelectorAll(".pp-lines[data-prefix]").forEach(renumber); });
  recalc(); calcWork();

  // a Print button, and long text boxes grow to fit their text so nothing is cut off on paper
  var bar = document.createElement("div"); bar.className = "pp-printbar";
  var btn = document.createElement("button"); btn.type = "button"; btn.textContent = "Print this page";
  btn.addEventListener("click", function () { window.print(); });
  bar.appendChild(btn); sheet.parentNode.insertBefore(bar, sheet);
  window.addEventListener("beforeprint", function () {
    sheet.querySelectorAll("textarea").forEach(function (t) { t.style.height = "auto"; t.style.height = t.scrollHeight + "px"; });
  });
})();
