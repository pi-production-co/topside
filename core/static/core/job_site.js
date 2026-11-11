// Job form: the Site box follows the Customer box.
//  - Once a customer is picked, the Site list shows only that customer's addresses (with a link to show every address).
//  - If the site is empty and the customer has exactly one address, it is picked for you.
//  - "Add another site" opens with the customer already filled in.
// If anything is missing the form simply behaves as it always did.
(function () {
  function start() {
    var $ = window.django && window.django.jQuery;
    var contact = document.getElementById("id_primary_contact"), site = document.getElementById("id_site");
    if (!$ || !contact || !site) return;
    var url = site.getAttribute("data-ajax--url") || "/app/autocomplete/";
    var showAll = false, note = null;

    $.ajaxPrefilter(function (opts) {                       // add the customer to the Site box's search requests
      if (!opts.url || opts.url.indexOf(url) !== 0) return;
      var d = typeof opts.data === "string" ? opts.data : "";
      if (d.indexOf("model_name=job") < 0 || d.indexOf("field_name=site") < 0) return;
      if (showAll || !contact.value) return;
      opts.data = d + "&contact=" + encodeURIComponent(contact.value);
    });

    function ensureNote() {
      if (note) return note;
      note = document.createElement("div");
      note.style.cssText = "font-size:12px;margin-top:6px;opacity:.85";
      var holder = site.closest(".related-widget-wrapper") || site.parentElement;
      holder.insertAdjacentElement("afterend", note);
      return note;
    }
    function draw() {
      var n = ensureNote();
      if (!contact.value) { n.textContent = ""; return; }
      var who = (contact.options[contact.selectedIndex] || {}).text || "this customer";
      n.textContent = "";
      n.appendChild(document.createTextNode(showAll ? "Showing every address. " : "Showing " + who + "'s addresses. "));
      var a = document.createElement("a");
      a.href = "#"; a.textContent = showAll ? "Show only " + who + "'s" : "Show all addresses";
      a.addEventListener("click", function (e) { e.preventDefault(); showAll = !showAll; draw(); });
      n.appendChild(a);
    }
    function addLink() {                                    // "Add another site" starts with this customer picked
      var link = document.getElementById("add_id_site");
      if (!link) return;
      var u = new URL(link.getAttribute("href"), window.location.origin);
      if (contact.value) u.searchParams.set("contact", contact.value); else u.searchParams.delete("contact");
      link.setAttribute("href", u.pathname + u.search);
    }
    function onContact() {
      showAll = false; draw(); addLink();
      if (!contact.value || site.value) return;
      var asked = contact.value;
      $.getJSON(url, { term: "", app_label: "core", model_name: "job", field_name: "site", contact: asked }, function (r) {
        if (contact.value !== asked || site.value) return;
        if (r.results && r.results.length === 1) {
          var o = new Option(r.results[0].text, r.results[0].id, true, true);
          $(site).append(o).trigger("change");
        }
      });
    }
    $(contact).on("change", onContact);
    onContact();
    buildings($, site);
  }

  // The Building box follows the Site box: only the buildings at that address are offered, and "+" opens the add form with the address filled in,
  // so two campus buildings that share a street address are just two buildings under one address.
  function buildings($, site) {
    var building = document.getElementById("id_building");
    if (!building) return;
    var url = building.getAttribute("data-ajax--url") || "/app/autocomplete/";
    $.ajaxPrefilter(function (opts) {
      if (!opts.url || opts.url.indexOf(url) !== 0) return;
      var d = typeof opts.data === "string" ? opts.data : "";
      if (d.indexOf("model_name=job") < 0 || d.indexOf("field_name=building") < 0 || !site.value) return;
      opts.data = d + "&property=" + encodeURIComponent(site.value);
    });
    var note = document.createElement("div");
    note.style.cssText = "font-size:12px;margin-top:6px;opacity:.85";
    (building.closest(".related-widget-wrapper") || building.parentElement).insertAdjacentElement("afterend", note);
    function onSite() {
      var link = document.getElementById("add_id_building");
      if (link) {
        var u = new URL(link.getAttribute("href"), window.location.origin);
        if (site.value) u.searchParams.set("property", site.value); else u.searchParams.delete("property");
        link.setAttribute("href", u.pathname + u.search);
      }
      note.textContent = site.value ? "Showing the buildings at this address. A building that is not listed: use the + to add it here." : "Pick an address first to see its buildings.";
    }
    $(site).on("change", onSite);
    onSite();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { setTimeout(start, 0); }); else setTimeout(start, 0);
})();
