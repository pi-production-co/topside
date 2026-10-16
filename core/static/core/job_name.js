// New-job form: the Job name starts as "Re-roof 2026.10.15" (type + day). If the job type changes and the name is still the
// suggestion, swap the prefix; once someone types their own name it is left alone.
function setUpJobName() {
  var type = document.getElementById("id_job_type"), name = document.getElementById("id_name");
  if (!type || !name) return;
  var PREFIX = {retail: "Re-roof", insurance: "Re-roof", repair: "Repair", commercial: "Commercial"};
  var pattern = /^(Re-roof|Repair|Commercial) (\d{4}\.\d{2}\.\d{2})$/;
  var last = type.value;
  type.addEventListener("change", function () {
    var m = pattern.exec(name.value.trim());
    if (m) name.value = (PREFIX[type.value] || "Re-roof") + " " + m[2];
    last = type.value;
  });
}
// This file loads in the page head, before the form exists, so wait for the page.
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", setUpJobName); else setUpJobName();
