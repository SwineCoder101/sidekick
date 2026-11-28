// Shared logic for the mock clinic. Nothing is stored or sent anywhere.
(function () {
  var CLINICS = {
    a: {
      name: "Harbourside Example Clinic",
      address: "1 Example Quay, London E16 1AA",
      phone: "020 7946 0101",
      price: 79,
      seed: 3
    },
    b: {
      name: "Canal Street Example Practice",
      address: "22 Example Canal Street, London E15 2BB",
      phone: "020 7946 0202",
      price: 95,
      seed: 7
    }
  };

  var params = new URLSearchParams(window.location.search);
  var key = params.get("clinic") === "b" ? "b" : "a";
  var clinic = CLINICS[key];

  var WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December"];

  function pad(n) { return n < 10 ? "0" + n : "" + n; }

  function isoDate(d) {
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function longDate(d) {
    return WEEKDAYS[d.getDay()] + " " + d.getDate() + " " + MONTHS[d.getMonth()] + " " + d.getFullYear();
  }

  function parseSlot(value) {
    // "2026-12-01T10:30" in UK local time
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || "");
    if (!m) { return null; }
    return {
      date: new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])),
      time: m[4] + ":" + m[5],
      iso: m[1] + "-" + m[2] + "-" + m[3] + "T" + m[4] + ":" + m[5]
    };
  }

  function describeSlot(value) {
    var s = parseSlot(value);
    return s ? longDate(s.date) + " at " + s.time : "";
  }

  // Deterministic availability so repeated runs see the same calendar.
  function isAvailable(dateIso, time) {
    var text = dateIso + time + key;
    var h = clinic.seed;
    for (var i = 0; i < text.length; i++) { h = (h * 31 + text.charCodeAt(i)) % 9973; }
    return h % 3 !== 0;
  }

  function slotsFor(d) {
    var day = d.getDay();
    if (day === 0 || day === 6) { return []; }
    var out = [];
    for (var hour = 9; hour <= 16; hour++) {
      ["00", "30"].forEach(function (min) {
        var time = pad(hour) + ":" + min;
        out.push({ time: time, available: isAvailable(isoDate(d), time) });
      });
    }
    return out;
  }

  function withClinic(path, extra) {
    var q = new URLSearchParams(extra || {});
    if (key === "b") { q.set("clinic", "b"); }
    var fail = params.get("fail");
    if (fail) { q.set("fail", fail); }
    var s = q.toString();
    return s ? path + "?" + s : path;
  }

  function fillHeader() {
    document.querySelectorAll("[data-clinic-name]").forEach(function (el) { el.textContent = clinic.name; });
    document.querySelectorAll("[data-clinic-address]").forEach(function (el) { el.textContent = clinic.address; });
    document.querySelectorAll("[data-clinic-phone]").forEach(function (el) { el.textContent = clinic.phone; });
    document.querySelectorAll("[data-clinic-price]").forEach(function (el) { el.textContent = "£" + clinic.price; });
    document.querySelectorAll("a[data-link]").forEach(function (el) {
      el.setAttribute("href", withClinic(el.getAttribute("data-link")));
    });
    document.title = document.title.replace("Clinic", clinic.name);
  }

  function cookieBanner() {
    var decided = false;
    try { decided = window.sessionStorage.getItem("cookie-choice") !== null; } catch (e) { decided = false; }
    if (decided) { return; }
    var banner = document.createElement("div");
    banner.id = "cookie-banner";
    banner.setAttribute("role", "dialog");
    banner.setAttribute("aria-label", "Cookie choices");
    banner.innerHTML =
      "<p>We use cookies to run this site. Optional cookies help us improve it.</p>" +
      "<button type='button' id='cookies-accept'>Accept all</button>" +
      "<button type='button' class='secondary' id='cookies-reject'>Reject non-essential</button>";
    document.body.appendChild(banner);
    function choose(value) {
      try { window.sessionStorage.setItem("cookie-choice", value); } catch (e) { /* ignore */ }
      banner.remove();
    }
    document.getElementById("cookies-accept").addEventListener("click", function () { choose("all"); });
    document.getElementById("cookies-reject").addEventListener("click", function () { choose("essential"); });
  }

  window.MockClinic = {
    clinic: clinic,
    params: params,
    isoDate: isoDate,
    longDate: longDate,
    parseSlot: parseSlot,
    describeSlot: describeSlot,
    slotsFor: slotsFor,
    isAvailable: isAvailable,
    withClinic: withClinic
  };

  document.addEventListener("DOMContentLoaded", function () {
    fillHeader();
    cookieBanner();
  });
})();
