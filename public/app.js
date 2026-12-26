// wanderlust client: drag-and-drop import. theme/palette/font are the
// shared casu selector's job (themes.casuconsulto.click), not this file's.
(function () {
  "use strict";
  var drop = document.getElementById("drop");
  if (!drop) return;
  var status = document.getElementById("import-status");
  var input = document.getElementById("file-input");

  function send(file) {
    status.textContent = "importing " + file.name + " …";
    fetch("/api/import?filename=" + encodeURIComponent(file.name), {
      method: "POST",
      body: file
    }).then(function (r) {
      return r.json().then(function (data) { return { ok: r.ok, data: data }; });
    }).then(function (res) {
      if (!res.ok) {
        status.textContent = "import refused: " + (res.data.error || "unknown error");
        return;
      }
      status.textContent = "imported " + res.data.samples_added + " samples, " +
        res.data.segments_added + " segments. reloading …";
      setTimeout(function () { location.href = "/"; }, 600);
    }).catch(function (err) {
      status.textContent = "import failed: " + err.message;
    });
  }

  ["dragenter", "dragover"].forEach(function (ev) {
    drop.addEventListener(ev, function (e) {
      e.preventDefault();
      drop.classList.add("over");
    });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    drop.addEventListener(ev, function (e) {
      e.preventDefault();
      drop.classList.remove("over");
    });
  });
  drop.addEventListener("drop", function (e) {
    var file = e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) send(file);
  });
  if (input) {
    input.addEventListener("change", function () {
      if (input.files && input.files[0]) send(input.files[0]);
    });
  }
})();
