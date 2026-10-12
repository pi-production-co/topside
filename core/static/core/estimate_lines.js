/* Estimate lines: picking a price-book item fills in the description, price and cost of that row. */
(function () {
  document.addEventListener("change", function (ev) {
    var sel = ev.target;
    if (!sel || sel.tagName !== "SELECT" || !/-price_book_item$/.test(sel.name || "") || !sel.value) return;
    var prefix = sel.name.replace(/price_book_item$/, "");
    fetch("/admin/pricebook/" + encodeURIComponent(sel.value) + "/", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        var set = function (name, val) { var el = document.getElementsByName(prefix + name)[0]; if (el) el.value = val; };
        set("description", d.description);
        set("unit_price_cents", d.price_cents);
        set("unit_cost_cents", d.cost_cents);
        var q = document.getElementsByName(prefix + "quantity")[0];
        if (q && (!q.value || Number(q.value) === 0)) q.value = 1;
      });
  });
})();
