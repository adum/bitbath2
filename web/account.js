"use strict";

const PlayerAccount = (() => {
  const key = "bitbath.session";
  let session = null;
  let onSuccess;
  let dialog, form, title, submit, toggle, status, nameField, emailField, passwordField, mode;
  const profileUrl = id => "/player.html?id=" + encodeURIComponent(id);
  // A page with no account service behind it plays without an account: one
  // opened as a file, or one from `bitbath serve` or scripts/serve.py, which
  // answer that there is no such call. The hosted site is https, so it is
  // never asked; a worker run locally over http answers 401, and keeps its login.
  const localSession = { token: "", local: true, user: { id: "local", name: "Human" } };
  let local = location.protocol === "file:";
  const probe = local || location.protocol !== "http:" ? Promise.resolve()
    : fetch("/api/account/me", { cache: "no-store" }).then(r => { local = r.status === 404; }, () => {});
  /** With no account service there is nobody to log in as, so the pages' login controls go. */
  function playLocally() {
    if (!local) return;
    for (const el of document.querySelectorAll("[data-account]")) el.hidden = true;
    window.dispatchEvent(new Event("bitbath-account"));
  }
  function token() {
    try { return localStorage.getItem(key); } catch { return null; }
  }
  function changed(next) {
    session = next;
    const user = next?.user;
    for (const el of document.querySelectorAll("[data-account]")) {
      const control = document.createElement(user ? "a" : "button");
      control.dataset.account = "";
      control.textContent = user ? user.name : "Log in";
      control.title = user ? "View your player profile" : "Log in or create an account";
      if (user) control.href = profileUrl(user.id);
      else { control.type = "button"; control.onclick = () => show(); }
      el.replaceWith(control);
    }
    window.dispatchEvent(new Event("bitbath-account"));
  }
  function invalidate(value) {
    if (value !== token()) return;
    localStorage.removeItem(key);
    changed(null);
  }
  async function logout(value) {
    const response = await fetch("/api/account/logout", { method: "POST", headers: { Authorization: "Bearer " + value } });
    if (!response.ok) throw new Error("Could not log out. Try again.");
    invalidate(value);
  }
  async function refresh() {
    await probe;
    if (local) return localSession;
    const value = token();
    if (!value) { if (session) changed(null); return null; }
    const response = await fetch("/api/account/me", { headers: { Authorization: "Bearer " + value }, cache: "no-store" });
    if (value !== token()) return null;
    if (response.status === 401) { invalidate(value); return null; }
    if (!response.ok) throw new Error("Could not reach your account. Try again.");
    const { user, ratings } = await response.json();
    if (value !== token()) return null;
    if (session?.token !== value) changed({ token: value, user, ratings });
    else Object.assign(session, { user, ratings });
    return session;
  }
  function clearStatus() {
    status.textContent = "";
    emailField.removeAttribute("aria-invalid");
  }
  function render(view) {
    mode = view;
    const registering = view === "register";
    title.textContent = registering ? "Create account" : "Log in";
    clearStatus();
    nameField.parentElement.hidden = !registering;
    nameField.required = registering;
    // Logging in takes the account's name or its email. Registering needs the email.
    emailField.previousSibling.data = registering ? "Email" : "Username or email";
    emailField.type = registering ? "email" : "text";
    passwordField.autocomplete = registering ? "new-password" : "current-password";
    submit.textContent = registering ? "Create account" : "Log in";
    toggle.textContent = registering ? "Already registered? Log in" : "Create an account";
    passwordField.value = "";
  }
  function makeDialog() {
    dialog = document.createElement("dialog");
    dialog.className = "account-dialog";
    dialog.setAttribute("aria-labelledby", "account-title");
    dialog.innerHTML = '<div class="account-head"><h2 id="account-title"></h2><button type="button" class="account-close" aria-label="Close">×</button></div>' +
      '<form class="account-form"><label>Username<input name="name" autocomplete="nickname" maxlength="48"></label>' +
      '<label>Email<input name="email" type="email" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="254" aria-errormessage="account-error" required></label>' +
      '<label>Password<input name="password" type="password" required></label><button class="account-submit"></button></form>' +
      '<p class="account-status" id="account-error" role="status"></p><button type="button" class="account-toggle"></button>';
    document.body.append(dialog);
    form = dialog.querySelector("form");
    [nameField, emailField, passwordField] = form.querySelectorAll("input");
    title = dialog.querySelector("h2");
    submit = form.querySelector("button");
    toggle = dialog.querySelector(".account-toggle");
    status = dialog.querySelector("[role=status]");
    emailField.addEventListener("input", clearStatus);
    dialog.querySelector(".account-close").onclick = () => dialog.close();
    toggle.onclick = () => { render(mode === "login" ? "register" : "login"); (mode === "register" ? nameField : emailField).focus(); };
    dialog.addEventListener("close", () => {
      passwordField.value = "";
      onSuccess?.(null);
      onSuccess = null;
    });
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      clearStatus();
      submit.disabled = toggle.disabled = true;
      const input = mode === "register"
        ? { name: nameField.value, email: emailField.value, password: passwordField.value }
        : { login: emailField.value, password: passwordField.value };
      try {
        const res = await fetch("/api/account/" + mode, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input) });
        const data = await res.json();
        if (!res.ok && data.field === "login") {
          if (dialog.open && mode === "login" && emailField.value === input.login) {
            status.textContent = data.error;
            emailField.setAttribute("aria-invalid", "true");
            emailField.focus();
          }
          return;
        }
        if (!res.ok) throw new Error(data.error);
        localStorage.setItem(key, data.token);
        changed(data);
        onSuccess?.(data);
        onSuccess = null;
        dialog.close();
      } catch (err) { status.textContent = err.message || "Could not sign in. Try again."; }
      finally { submit.disabled = toggle.disabled = false; }
    };
  }
  function show(callback) {
    if (!dialog) makeDialog();
    if (dialog.open) return;
    onSuccess = callback;
    render("login");
    dialog.showModal();
    emailField.focus();
  }
  async function requireUser() {
    const existing = await refresh();
    if (existing) return existing;
    const signedIn = await new Promise(resolve => show(resolve));
    if (!signedIn) throw new Error("Sign in to start a game.");
    return signedIn;
  }
  for (const el of document.querySelectorAll("[data-account]")) el.onclick = () => show();
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) {
      changed(null);
      refresh().catch(() => {});
    }
  });
  const ready = probe.then(playLocally).then(refresh).catch(() => null);
  const links = [...document.querySelectorAll('nav a[href="challenges.html"],header a[data-challenges]')];
  // Play goes to the player's games in progress while there are any, and to a new game otherwise.
  const playLinks = [...document.querySelectorAll('nav a[href="play.html"],nav a[href="games.html"]')];
  const gameLinks = [...document.querySelectorAll("[data-games]")];
  /**
   * The menus' numbers: Challenges counts the invitations waiting for this
   * player's answer, and Play the games against people in progress, which
   * both players see alike.
   */
  function counts({awaiting = 0, playing = 0, yourTurn = 0, unfinished = 0} = {}) {
    for (const link of links) link.textContent = awaiting ? "Challenges ("+awaiting+")" : "Challenges";
    const about = playing ? "Games in progress against people: "+playing+(yourTurn ? ", your turn in "+yourTurn : "") : "";
    for (const [link, word] of [...playLinks.map(l => [l, "Play"]), ...gameLinks.map(l => [l, "Your games"])]) {
      link.textContent = playing ? word+" ("+playing+")" : word;
      if (about) link.title = about; else link.removeAttribute("title");
    }
    for (const link of playLinks) link.href = (playing || unfinished ? "games.html" : "play.html") + link.search;
  }
  async function notices() {
    for (const link of document.querySelectorAll("[data-challenges],[data-games]")) link.hidden = local;
    if (!links.length && !playLinks.length && !gameLinks.length || document.hidden) return;
    const active = session;
    if (!active) return counts();
    try {
      const r = await fetch("/api/challenges/count",{headers:{Authorization:"Bearer "+active.token},cache:"no-store"});
      if (!r.ok) return;
      const numbers = await r.json();
      if (session === active) counts(numbers);
    } catch {}
  }
  ready.then(notices);
  window.addEventListener("bitbath-account",notices);
  window.addEventListener("focus",notices);
  if (links.length || playLinks.length || gameLinks.length) setInterval(notices,30000);
  return {
    requireUser, invalidate, logout, ready, refresh, profileUrl,
    /** Whether the page plays without an account. False until `ready` has found out. */
    get local() { return local; },
    get session() { return local ? localSession : session?.token === token() ? session : null; },
    get adminSession() { const current = this.session; return current?.user.admin ? current : null; },
  };
})();
