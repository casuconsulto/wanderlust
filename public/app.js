// wanderlust client: theme/palette/font selection (persisted, font follows
// theme until overridden) and drag-and-drop import. pages are
// server-rendered; this only enhances.
(function () {
  var root = document.documentElement;
  var themeFonts = { phosphor: "mono", bbs: "mono", terminal: "mono", hub: "sans" };

  function apply(key, value) {
    root.dataset[key] = value;
    try { localStorage.setItem("wanderlust." + key, value); } catch (e) {}
    var select = document.getElementById(key + "-select");
    if (select) select.value = value;
  }

  ["theme", "palette", "font"].forEach(function (key) {
    var select = document.getElementById(key + "-select");
    if (!select) return;
    select.value = root.dataset[key] || select.value;
    select.addEventListener("change", function () {
      apply(key, select.value);
      if (key === "theme") {
        var fontOverridden = false;
        try { fontOverridden = !!localStorage.getItem("wanderlust.font"); } catch (e) {}
        if (!fontOverridden && themeFonts[select.value]) {
          root.dataset.font = themeFonts[select.value];
          var fontSelect = document.getElementById("font-select");
          if (fontSelect) fontSelect.value = themeFonts[select.value];
        }
      }
    });
  });

  var drop = document.getElementById("drop");
  var input = document.getElementById("file-input");
  var status = document.getElementById("import-status");
  if (!drop || !input) return;

  function importFiles(files) {
    if (!files.length) return;
    status.textContent = "importing " + files.length + " file(s)…";
    var chain = Promise.resolve();
    var messages = [];
    Array.prototype.forEach.call(files, function (file) {
      chain = chain.then(function () {
        return file.text().then(function (text) {
          return fetch("/api/import?filename=" + encodeURIComponent(file.name), {
            method: "POST",
            headers: { "Content-Type": "text/plain" },
            body: text,
          }).then(function (res) {
            return res.json().then(function (data) {
              if (!res.ok) throw new Error(data.error || res.status);
              messages.push(
                file.name + ": " +
                (data.duplicate
                  ? "already imported, nothing changed"
                  : data.inserted + " records in, " + data.skipped + " already known")
              );
            });
          });
        }).catch(function (err) {
          messages.push(file.name + ": " + err.message);
        });
      });
    });
    chain.then(function () {
      status.innerHTML = messages.join("<br>") +
        '<br><a href="/trips">see trips</a> · <a href="/">see days</a>';
    });
  }

  input.addEventListener("change", function () { importFiles(input.files); });
  ["dragenter", "dragover"].forEach(function (name) {
    drop.addEventListener(name, function (event) {
      event.preventDefault();
      drop.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    drop.addEventListener(name, function (event) {
      event.preventDefault();
      drop.classList.remove("dragging");
    });
  });
  drop.addEventListener("drop", function (event) {
    importFiles(event.dataTransfer.files);
  });
})();
