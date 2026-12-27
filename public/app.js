// wanderlust client: private-mode auth controls (login page +
// logged-in chrome) and drag-and-drop import. theme/palette/font
// are the shared casu selector's job (themes.casuconsulto.click),
// not this file's. auth controls exist only where the server
// rendered them: logged out = passkey + passcode fallback on
// /login, logged in = enroll + log out in the chrome, no passcode
// field. the open synthetic demo renders neither.
(function () {
  "use strict";

  var NEXT_PATHS = ["/", "/trips", "/patterns", "/import"];
  function safeNext(value) {
    return NEXT_PATHS.indexOf(value) >= 0 ? value : "/";
  }

  function b64uToBuf(s) {
    var b64 = s.replace(/-/g, "+").replace(/_/g, "/");
    b64 += "=".repeat((4 - b64.length % 4) % 4);
    var bin = atob(b64);
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes.buffer;
  }
  function bufToB64u(buf) {
    var bytes = new Uint8Array(buf);
    var bin = "";
    for (var i = 0; i < bytes.length; i += 8192) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
    }
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_")
      .replace(/=+$/, "");
  }

  function fetchJson(url, opts) {
    opts = opts || {};
    opts.credentials = "same-origin";
    return fetch(url, opts).then(function (r) {
      return r.json().catch(function () { return {}; })
        .then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
    });
  }
  function postJson(url, body) {
    return fetchJson(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (res) {
      if (!res.ok) {
        throw new Error(res.data.error || ("http " + res.status));
      }
      return res.data;
    });
  }
  function passkeyCall(action, extra) {
    var body = { action: action };
    if (extra) {
      for (var k in extra) body[k] = extra[k];
    }
    return postJson("/api/auth/passkey", body);
  }

  var statusEl = document.getElementById("auth-status");
  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }
  function setBusy(busy) {
    ["auth-passkey-login", "auth-passcode-login",
     "auth-passkey-enroll", "auth-logout"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) {
        el.disabled = busy;
        el.setAttribute("aria-busy", busy ? "true" : "false");
      }
    });
  }

  // logged out: passkey login (discoverable, rp is this host).
  var passkeyLogin = document.getElementById("auth-passkey-login");
  if (passkeyLogin) {
    passkeyLogin.addEventListener("click", function () {
      if (!window.PublicKeyCredential || !navigator.credentials) {
        setStatus("▲ passkeys are not available in this browser — use the passcode");
        return;
      }
      setBusy(true);
      setStatus("◆ waiting for passkey…");
      passkeyCall("login-options").then(function (d) {
        var o = d.options;
        o.challenge = b64uToBuf(o.challenge);
        o.allowCredentials = (o.allowCredentials || []).map(function (c) {
          return { type: c.type, id: b64uToBuf(c.id),
                   transports: c.transports || ["internal", "hybrid"] };
        });
        return navigator.credentials.get({ publicKey: o })
          .then(function (cred) {
            return passkeyCall("login", {
              token: d.token,
              credential: { id: cred.id, response: {
                clientDataJSON: bufToB64u(cred.response.clientDataJSON),
                authenticatorData: bufToB64u(cred.response.authenticatorData),
                signature: bufToB64u(cred.response.signature)
              } }
            });
          });
      }).then(function () {
        setStatus("● logged in");
        location.assign(safeNext(passkeyLogin.getAttribute("data-next")));
      }).catch(function (err) {
        setStatus("▲ passkey login failed: " + err.message);
        setBusy(false);
      });
    });
  }

  // logged out: passcode fallback.
  var passcodeForm = document.getElementById("auth-passcode-form");
  if (passcodeForm) {
    passcodeForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var input = document.getElementById("auth-passcode");
      var code = input.value.trim();
      if (!code) {
        setStatus("▲ enter passcode first");
        input.focus();
        return;
      }
      setBusy(true);
      setStatus("◆ checking passcode…");
      postJson("/api/auth", { passcode: code }).then(function () {
        input.value = "";
        setStatus("● logged in");
        location.assign(safeNext(passcodeForm.getAttribute("data-next")));
      }).catch(function (err) {
        setStatus("▲ passcode not accepted: " + err.message);
        setBusy(false);
      });
    });
  }

  // logged in: enroll a passkey on this device (session-only
  // server-side; the button only exists in a logged-in chrome).
  var enroll = document.getElementById("auth-passkey-enroll");
  if (enroll) {
    enroll.addEventListener("click", function () {
      if (!window.PublicKeyCredential || !navigator.credentials) {
        setStatus("▲ passkeys are not available in this browser");
        return;
      }
      setBusy(true);
      setStatus("◆ waiting to enroll passkey…");
      passkeyCall("register-options").then(function (d) {
        var o = d.options;
        o.challenge = b64uToBuf(o.challenge);
        o.user.id = b64uToBuf(o.user.id);
        o.excludeCredentials = (o.excludeCredentials || []).map(function (c) {
          return { type: c.type, id: b64uToBuf(c.id),
                   transports: c.transports || ["internal", "hybrid"] };
        });
        return navigator.credentials.create({ publicKey: o })
          .then(function (cred) {
            return passkeyCall("register", {
              token: d.token,
              label: navigator.platform || "",
              transports: cred.response.getTransports
                ? cred.response.getTransports() : [],
              credential: { id: cred.id, response: {
                clientDataJSON: bufToB64u(cred.response.clientDataJSON),
                attestationObject: bufToB64u(cred.response.attestationObject)
              } }
            });
          });
      }).then(function (out) {
        setStatus(out.already
          ? "● that passkey is already enrolled"
          : "● passkey enrolled on this device");
        setBusy(false);
        refreshStatus();
      }).catch(function (err) {
        setStatus("▲ enroll failed: " + err.message +
          " — if this device already holds an enrolled passkey, it cannot enroll twice");
        setBusy(false);
      });
    });
  }

  var logout = document.getElementById("auth-logout");
  if (logout) {
    logout.addEventListener("click", function () {
      setBusy(true);
      postJson("/api/auth/logout", {}).then(function () {
        location.assign("/login");
      }).catch(function (err) {
        setStatus("▲ log out failed: " + err.message);
        setBusy(false);
      });
    });
  }

  // logged-in chrome: name the enrolled count for this host.
  // enrolled is a store count, not this device, so it never
  // hides the enroll button.
  function refreshStatus() {
    if (!enroll && !logout) return;
    fetchJson("/api/auth/status").then(function (res) {
      if (!res.ok || !res.data.authed) return;
      var n = Number(res.data.enrolled || 0);
      setStatus(n > 0
        ? "● logged in · " + n + " passkey" + (n === 1 ? "" : "s") +
          " enrolled for this host"
        : "● logged in · no passkey enrolled for this host");
    }).catch(function () { /* server-rendered status stands */ });
  }
  refreshStatus();

  // drag-and-drop import (private session or local copy; the
  // synthetic demo renders no drop zone).
  var drop = document.getElementById("drop");
  if (!drop) return;
  var importStatus = document.getElementById("import-status");
  var input = document.getElementById("file-input");

  function send(file) {
    importStatus.textContent = "importing " + file.name + " …";
    fetch("/api/import?filename=" + encodeURIComponent(file.name), {
      method: "POST",
      credentials: "same-origin",
      body: file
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
