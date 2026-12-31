// wanderlust client: private-mode auth controls (logged-in
// chrome log out; login is unified auth at the IdP) and
// drag-and-drop import. theme/palette/font are the shared casu
// selector's job (themes.casuconsulto.click), not this file's.
// the open synthetic demo renders no auth controls.
(function () {
  "use strict";

  var NEXT_PATHS = ["/", "/trips", "/patterns", "/import"];
  function safeNext(value) {
    return NEXT_PATHS.indexOf(value) >= 0 ? value : "/";
  }


  var statusEl = document.getElementById("auth-status");
  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }
  // unified auth: login happens at the IdP (server 303s /login
  // there); here only log out + status, with the session csrf
  // token from /api/auth/status on the logout post.
  var logout = document.getElementById("auth-logout");
  if (logout) {
    logout.addEventListener("click", function () {
      logout.disabled = true;
      fetchJson("/api/auth/status").then(function (res) {
        return fetch("/api/auth/logout", {
          method: "POST", credentials: "same-origin",
          headers: { "x-csrf-token": (res.data && res.data.csrf) || "" }
        });
      }).then(function () {
        location.assign("/login");
      }).catch(function (err) {
        setStatus("\u25b2 log out failed: " + err.message);
        logout.disabled = false;
      });
    });
    fetchJson("/api/auth/status").then(function (res) {
      if (res.ok && res.data.authed && res.data.username) {
        setStatus("\u25cf logged in as " + res.data.username);
      }
    }).catch(function () { /* server-rendered status stands */ });
  }

  // drag-and-drop import (private session or local copy; the
  // synthetic demo renders no drop zone).
  var drop = document.getElementById("drop");
  if (!drop) return;
  var importStatus = document.getElementById("import-status");
  var input = document.getElementById("file-input");

  function send(file) {
    importStatus.textContent = "importing " + file.name + " …";
    fetchJson("/api/auth/status").then(function (res) {
      return fetch("/api/import?filename=" + encodeURIComponent(file.name), {
        method: "POST",
        credentials: "same-origin",
        headers: { "x-csrf-token": (res.data && res.data.csrf) || "" },
        body: file
      });
    }).then(function (r) {
      if (r.status === 401) {
        location.assign("/login?next=" + encodeURIComponent("/import"));
        return null;
      }
      return r.json().then(function (data) { return { ok: r.ok, data: data }; });
    }).then(function (res) {
      if (!res) return;
      if (!res.ok) {
        importStatus.textContent = "import refused: " + (res.data.error || "unknown error");
        return;
      }
      importStatus.textContent = "imported " + res.data.samples_added + " samples, " +
        res.data.segments_added + " segments. reloading …";
      setTimeout(function () { location.href = "/"; }, 600);
    }).catch(function (err) {
      importStatus.textContent = "import failed: " + err.message;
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
