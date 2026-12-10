"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const form = $("settings-form"), field = $("description"), status = $("settings-status");
  let version = 0;
  let saved = "";

  function updateForm() {
    const value = field.value.trim();
    const length = Array.from(value).length;
    $("description-count").textContent = length + " / 280";
    field.setAttribute("aria-invalid", String(length > 280));
    $("save").disabled = field.disabled || value === saved || length > 280;
    if (length > 280) status.textContent = "Use 280 characters or fewer.";
  }

  async function settingsRequest(session, changes) {
    const options = { headers: { Authorization: "Bearer " + session.token }, cache: "no-store" };
    if (changes) {
      options.method = "PATCH";
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(changes);
    }
    const response = await fetch("/api/account/settings", options);
    if (response.status === 401) PlayerAccount.invalidate(session.token);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not reach your account.");
    return data.settings;
  }

  async function load() {
    const current = ++version;
    const session = PlayerAccount.session;
    form.hidden = $("retry").hidden = $("profile-link").hidden = true;
    field.value = saved = "";
    field.disabled = false;
    $("sign-in").hidden = Boolean(session?.token) || Boolean(PlayerAccount.local);
    if (!session?.token) {
      status.textContent = PlayerAccount.local ? "Account settings are available on the hosted site." : "Log in to edit your settings.";
      return;
    }
    $("profile-link").href = PlayerAccount.profileUrl(session.user.id);
    $("profile-link").hidden = false;
    status.textContent = "Loading settings.";
    try {
      const settings = await settingsRequest(session);
      if (version !== current) return;
      field.value = saved = settings.description;
      status.textContent = "";
      updateForm();
      form.hidden = false;
    } catch {
      if (version !== current) return;
      status.textContent = "Could not load settings.";
      $("retry").hidden = false;
    }
  }

  field.addEventListener("input", () => { status.textContent = ""; updateForm(); });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const session = PlayerAccount.session, current = version;
    if (!session?.token || $("save").disabled) return;
    field.disabled = $("save").disabled = true;
    status.textContent = "Saving changes.";
    try {
      const settings = await settingsRequest(session, { description: field.value.trim() });
      if (version !== current) return;
      field.value = saved = settings.description;
      status.textContent = "Changes saved.";
    } catch (error) {
      if (version === current) status.textContent = error.message || "Could not save changes. Try again.";
    } finally {
      if (version === current) { field.disabled = false; updateForm(); }
    }
  });
  $("retry").onclick = load;
  $("sign-in").onclick = () => document.querySelector("[data-account]").click();
  PlayerAccount.ready.then(() => { window.addEventListener("bitbath-account", load); load(); });
  window.addEventListener("pageshow", event => { if (event.persisted) PlayerAccount.refresh().then(load); });
})();
