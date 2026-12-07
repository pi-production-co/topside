// Job form: the Job name starts as "Re-roof 2026.10.15" (Job type + day). r396: when the Job type changes and the name is still a
// suggestion (any type + a date, or empty), the name follows the new type. Once someone types their own name it is left alone.
function setUpJobName() {
  var name = document.getElementById("id_name");
  var boxes = document.querySelectorAll('input[name="work_type"]');
  if (!name || !boxes.length) return;
  var PREFIX = {reroof: "Re-roof", repair: "Repair", construction: "General Construction", pmp: "PMP", emergency: "Emergency tarp"};
  var pattern = /^(Re-roof|Repair|General Construction|PMP|Emergency tarp|Commercial|Residential) (\d{4}\.\d{2}\.\d{2})$/;
  function today() {
    var d = new Date(), two = function (n) { return (n < 10 ? "0" : "") + n; };
    return d.getFullYear() + "." + two(d.getMonth() + 1) + "." + two(d.getDate());
  }
  boxes.forEach(function (box) {
    box.addEventListener("change", function () {
      if (!box.checked || !PREFIX[box.value]) return;
      var t = name.value.trim(), m = pattern.exec(t);
      if (m) name.value = PREFIX[box.value] + " " + m[2];
      else if (!t) name.value = PREFIX[box.value] + " " + today();
    });
  });
}
// This file loads in the page head, before the form exists, so wait for the page.
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", setUpJobName); else setUpJobName();
